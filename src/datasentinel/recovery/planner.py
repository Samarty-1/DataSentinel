"""Deterministic recovery planner: the non-LLM baseline that agents are compared against.

Maps the top root-cause hypothesis of an incident to a conservative plan. It only proposes actions
whose effect it can verify; everything else is escalated with the evidence.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pyarrow.compute as pc

from datasentinel.contracts import Alert
from datasentinel.core.ids import stable_id
from datasentinel.detection.engine import VOLUME_METRICS, expected_value
from datasentinel.incidents import DetectedIncident
from datasentinel.lakehouse import Lakehouse
from datasentinel.lakehouse.catalog import INTERVAL_PROPERTY
from datasentinel.lakehouse.expressions import col_in
from datasentinel.lineage import LineageGraph, NodeKind, node_kind
from datasentinel.orchestration import DAG
from datasentinel.rca import Hypothesis
from datasentinel.recovery.plan import Check, PlanStep, RecoveryPlan

NUMERIC_CHECK_COLUMNS = {"silver.orders": ("unit_price", "quantity"), "silver.payments": ("amount",)}
CONFIDENCE_FLOOR = 0.15
# Column profiles of what a task committed: the only alerts a broken transformation must leave.
VALUE_SHAPE_PREFIX = "profile."
# Silver validates rows before writing them, so quarantined rows broke the contract on the way in.
INPUT_REJECTED = frozenset({"rows_quarantined", "quarantine_rate"})
# A falling distinct ratio on bronze means repeated keys, which the silver merge collapses.
REPEATED_KEYS_PREFIX = "profile.distinct_ratio."
# Records an ingest task left unread on its topic (recorded on the bronze table it writes).
CONSUMER_LAG = "consumer_lag"
# Repeated records leave only these on a source's tables: more rows, repeated keys and the merge
# collapsing them, and (when they are re-sent late) late rows or a freshness rule.
REPEAT_SIGNALS = frozenset({"duplicates_merged", "late_rows"})
FRESHNESS_RULE = ("rule.", "_fresh")
# Delayed records arriving at once: a row count at least this many times its usual level (trial 18).
LATE_BURST = 1.5
# A task's own run outcomes (recorded on ``task:<id>``).
RUN_FAILED = frozenset({"failed", "attempts"})
# Its final attempt failed, so the interval's output is missing.
FINAL_ATTEMPT_FAILED = "failed"
# It ran (possibly after retries) but late.
RAN_LATE = frozenset({"duration_s", "finish_delay_s", "attempts"})
# A source's shortfall with nothing else wrong is re-checked this long after the incident started,
# and monitored if at least RETURNED of the missing records arrived by then (trial 19).
RECHECK = True
RECHECK_AFTER = timedelta(hours=18)
RETURNED = 0.5
# A steady increase can accumulate more than the entire shortfall without any delayed records.
# Require a catch-up burst during the recheck before treating the source as recovered.
RECHECK_REQUIRES_BURST = True
# Count the deficit for as long as the counts stay below usual, not only while the incident lasts:
# an incident can be an hour long while the source sends too little for several (trial 24).
EXTEND_SHORTFALL = True
# Measure the shortfall and its return against the level the source ran at in the hours before the
# incident, when that is above usual (trial 26). A source already sending more than usual keeps doing
# so after a loss, which otherwise reads as lost records coming back. Never below usual, so this can
# only shrink a return: it never turns an escalation into monitoring.
PRE_LEVEL = True
PRE_LEVEL_HOURS = 6
# Allow a crashed task's catch-up batches (trial 19); with CRASH_SCOPE, judge only its own lineage.
CATCH_UP = True
CRASH_SCOPE = False
# Repair what one task explains and escalate the rest of the incident (trial 21): a repair plan for a
# task also escalates every alert outside that task's lineage, and a crashed task is rerun when its
# own lineage shows only missed runs, whatever else the incident holds.
SPLIT_REMAINDER = True
# Count a task's late or retried runs on the source's own lineage as timing signals when judging a
# source (trial 26): a burst of delayed or re-sent records makes the tasks that read it run longer
# and finish later, which changes no data.
TASK_TIMING = True
# When the top hypothesis is a task that reads one source and did not fail, test that source's
# explanations (re-sent records, delayed records, a shortfall that came back) as if the source were
# the top hypothesis (trial 26): the ranker cannot always tell a source from the task reading it.
TASK_SOURCE = True
# A task's failure cannot change what was written before it ran: alerts on its inputs are not
# explained by a repair of the task and are escalated with the rest of the incident (trial 32).
UPSTREAM_UNEXPLAINED = True


def _days(start: datetime, end: datetime) -> list[date]:
    days, cursor = [], start.date()
    while cursor <= end.date():
        days.append(cursor)
        cursor += timedelta(days=1)
    return days


def _escalate(incident: DetectedIncident, reason: str, evidence: tuple[str, ...]) -> RecoveryPlan:
    return RecoveryPlan(
        plan_id=stable_id("plan", incident.incident_id, "escalate")[:32],
        incident_id=incident.incident_id,
        proposed_by="rule-planner",
        rationale=reason,
        evidence=evidence,
        steps=(PlanStep(op="escalate", params={"reason": reason}),),
    )


def last_good_snapshot(lakehouse: Lakehouse, table: str, before: datetime) -> int | None:
    """Newest snapshot of ``table`` written for an interval ending at or before ``before``."""
    best: tuple[datetime, int] | None = None
    for snap in lakehouse.snapshots(table):
        stamp = snap.summary.get(INTERVAL_PROPERTY)
        if stamp is None:
            continue
        written_for = datetime.fromisoformat(stamp)
        if written_for <= before and (best is None or written_for >= best[0]):
            best = (written_for, snap.snapshot_id)
    return None if best is None else best[1]


def _band_checks(lakehouse: Lakehouse, table: str, affected: list[date], snapshot: int) -> tuple[Check, ...]:
    """Bands from the table as it was at the last good snapshot (time travel): the pre-incident
    distribution of the same and the previous seven days."""
    window = sorted({d - timedelta(days=i) for d in affected for i in range(8)})
    history = lakehouse.read(table, row_filter=col_in("event_date", window), snapshot_id=snapshot)
    checks = []
    for column in NUMERIC_CHECK_COLUMNS.get(table, ()):
        if history.num_rows == 0 or column not in history.column_names:
            continue
        values = pc.drop_null(history.column(column))
        # Median and p95: a corruption of a minority of rows can leave the median inside its band.
        for q in (0.5, 0.95):
            reference = float(pc.quantile(values, q=q).to_pylist()[0])
            checks.append(
                Check(
                    kind="column_quantile_between",
                    table=table,
                    column=column,
                    dates=tuple(affected),
                    quantile=q,
                    low=reference * 0.5,
                    high=reference * 2.0,
                )
            )
    return tuple(checks)


def _interval(incident: DetectedIncident, dag: DAG) -> datetime:
    # Last full hour before the incident's first alert (alerts are stamped at hour end).
    return (incident.start - dag.schedule).replace(minute=0, second=0, microsecond=0)


def _gold_downstream(lineage: LineageGraph, node: str) -> list[str]:
    return sorted(
        t.removeprefix("task:")
        for t in lineage.downstream(node)
        if t.startswith("task:") and t.removeprefix("task:").startswith("gold_")
    )


def rebuild_plan(
    incident: DetectedIncident,
    task_id: str,
    lineage: LineageGraph,
    lakehouse: Lakehouse,
    dag: DAG,
    now: datetime,
    evidence: tuple[str, ...],
    proposed_by: str = "rule-planner",
) -> RecoveryPlan | None:
    """Roll a silver task's table back to before the incident and rebuild it and its gold models.

    ``None`` when no pre-incident snapshot survives.
    """
    task = dag.task(task_id)
    table = next(o for o in task.outputs if not o.endswith("_quarantine"))
    snapshot = last_good_snapshot(lakehouse, table, incident.start - timedelta(hours=2))
    if snapshot is None:
        return None
    affected = _days(incident.start - timedelta(hours=2), now)
    rerun = [task_id, *_gold_downstream(lineage, f"task:{task_id}")]
    return RecoveryPlan(
        plan_id=stable_id("plan", incident.incident_id, "rebuild", table)[:32],
        incident_id=incident.incident_id,
        proposed_by=proposed_by,
        rationale=f"{task_id} wrote abnormal output from normal input: restore {table} to before the "
        f"incident and rebuild it and its gold models from bronze",
        evidence=evidence,
        steps=(
            PlanStep(op="rollback_table", params={"table": table, "snapshot_id": snapshot}),
            PlanStep(
                op="rerun_tasks",
                params={
                    "task_ids": rerun,
                    "interval_start": _interval(incident, dag).isoformat(),
                    "dates": [d.isoformat() for d in affected],
                },
            ),
        ),
        checks=_band_checks(lakehouse, table, affected, snapshot),
    )


def rerun_plan(
    incident: DetectedIncident,
    task_ids: list[str],
    dag: DAG,
    now: datetime,
    evidence: tuple[str, ...],
    rationale: str,
    proposed_by: str = "rule-planner",
) -> RecoveryPlan:
    affected = _days(incident.start - timedelta(hours=2), now)
    return RecoveryPlan(
        plan_id=stable_id("plan", incident.incident_id, "rerun", *task_ids)[:32],
        incident_id=incident.incident_id,
        proposed_by=proposed_by,
        rationale=rationale,
        evidence=evidence,
        steps=(
            PlanStep(
                op="rerun_tasks",
                params={
                    "task_ids": task_ids,
                    "interval_start": _interval(incident, dag).isoformat(),
                    "dates": [d.isoformat() for d in affected],
                },
            ),
        ),
    )


def monitor_plan(
    incident: DetectedIncident,
    task_id: str,
    evidence: tuple[str, ...],
    proposed_by: str = "rule-planner",
    rationale: str | None = None,
) -> RecoveryPlan:
    return RecoveryPlan(
        plan_id=stable_id("plan", incident.incident_id, "none", task_id)[:32],
        incident_id=incident.incident_id,
        proposed_by=proposed_by,
        rationale=rationale
        or f"{task_id} resumes from its checkpoint on the next run; monitor that the backlog clears",
        evidence=evidence,
        steps=(PlanStep(op="none"),),
    )


def rebuild_objection(incident: DetectedIncident, table: str) -> str | None:
    """Why rebuilding ``table`` from bronze would not repair this incident; ``None`` if it could.

    A rebuild re-reads the same bronze rows, so it only helps when the transformation itself wrote
    wrong values. That leaves one signature: the column profiles of what the task committed moved.
    Quarantined rows say the input broke the contract instead, and timing or referential alerts
    alone (freshness, late rows) do not change when the same rows are written again.
    """
    metrics = {a.metric for a in incident.alerts if a.entity == table}
    if metrics & INPUT_REJECTED:
        return f"{table} quarantined rows: its input broke the contract, and a rebuild reads the same input"
    if not any(m.startswith(VALUE_SHAPE_PREFIX) for m in metrics):
        return f"the values committed to {table} did not change: a rebuild from bronze rewrites the same rows"
    return None


def duplicates_absorbed(incident: DetectedIncident) -> bool:
    """Every alert is a repeated key: a falling distinct ratio on bronze, or the silver merge
    collapsing versions of a key. Nothing past the merge moved, so there is nothing to repair."""
    return all(
        (a.entity.startswith("silver.") and a.metric == "duplicates_merged")
        or (
            a.entity.startswith("bronze.")
            and a.metric.startswith(REPEATED_KEYS_PREFIX)
            and a.expected is not None
            and a.value < a.expected
        )
        for a in incident.alerts
    )


def _repeated_key(a: Alert) -> bool:
    return a.metric == "duplicates_merged" or (
        a.metric.startswith(REPEATED_KEYS_PREFIX) and a.expected is not None and a.value < a.expected
    )


def _timing(a: Alert) -> bool:
    return (
        a.metric in REPEAT_SIGNALS
        or (a.metric.startswith(FRESHNESS_RULE[0]) and a.metric.endswith(FRESHNESS_RULE[1]))
        or (TASK_TIMING and node_kind(a.entity) is NodeKind.TASK and a.metric in RAN_LATE)
    )


def _source_alerts(incident: DetectedIncident, topic: str, lineage: LineageGraph) -> list[Alert]:
    chain = lineage.downstream(topic) | {topic}
    return [a for a in incident.alerts if a.entity in chain]


def repeated_records(incident: DetectedIncident, topic: str, lineage: LineageGraph) -> bool:
    """The source re-sent records it had already sent; the silver merge collapsed them.

    The alerts on the source's own tables show repeated keys, and every other alert there is a row
    count above its usual level or a timing signal. Unlike :func:`duplicates_absorbed`, row counts
    may move, and alerts outside the source's tables (another fault, noise) are not considered.
    Nothing past the merge changed, so there is nothing to repair (trial 17).
    """
    own = _source_alerts(incident, topic, lineage)

    def more_rows(a: Alert) -> bool:
        return a.metric in VOLUME_METRICS and a.expected is not None and a.value > a.expected

    return any(_repeated_key(a) for a in own) and all(
        _repeated_key(a) or more_rows(a) or _timing(a) for a in own
    )


def late_records(incident: DetectedIncident, topic: str, lineage: LineageGraph) -> bool:
    """Delayed records from the source have arrived: a burst well above the usual row count.

    Every alert on the source's own tables is a row count (in either direction: the shortfall while
    records were held back, then the burst), a timing signal or a repeated key, and at least one row
    count reached ``LATE_BURST`` times its usual level. Records that are lost never come back as a
    burst, so a shortfall alone is escalated (trial 18).
    """
    own = _source_alerts(incident, topic, lineage)

    def burst(a: Alert) -> bool:
        return a.metric in VOLUME_METRICS and a.expected is not None and a.value >= LATE_BURST * a.expected

    return any(burst(a) for a in own) and all(
        a.metric in VOLUME_METRICS or _repeated_key(a) or _timing(a) for a in own
    )


def _source_recovered(incident: DetectedIncident, topic: str, lineage: LineageGraph) -> str | None:
    """Why a source's alerts need no repair (records re-sent or delivered late), if they do not."""
    if repeated_records(incident, topic, lineage):
        return (
            f"{topic} re-sent records: more rows and repeated keys that the silver merge collapsed, "
            "and nothing else changed on its tables: monitor"
        )
    if late_records(incident, topic, lineage):
        return (
            f"{topic} delivered delayed records in a burst, and nothing else changed on its tables: monitor"
        )
    return None


def shortfall_only(incident: DetectedIncident, topic: str, lineage: LineageGraph) -> bool:
    """Fewer records than usual from the source, and nothing else on its tables but row counts and
    timing signals. Records held back and records lost look the same until the held-back ones arrive."""
    own = _source_alerts(incident, topic, lineage)

    def fewer(a: Alert) -> bool:
        return a.metric in VOLUME_METRICS and a.expected is not None and a.value < a.expected

    return any(fewer(a) for a in own) and all(a.metric in VOLUME_METRICS or _timing(a) for a in own)


def _pre_level(values: np.ndarray, first: int) -> float:
    """The source's count relative to usual over the hours before ``first``, floored at 1."""
    ratios = [
        values[i] / usual
        for i in range(max(0, first - PRE_LEVEL_HOURS), first)
        if (usual := expected_value(values, i)) and np.isfinite(values[i])
    ]
    return max(1.0, float(np.median(ratios))) if ratios else 1.0


def returned_fraction(
    rows: pd.Series, incident: DetectedIncident, decide_at: datetime, *, require_burst: bool = False
) -> float | None:
    """How much of a source's shortfall came back by ``decide_at``.

    ``rows`` is the hourly count of records read from the source. The deficit is what was missing
    against the usual level while the incident lasted; the return is the net count above the usual
    level from the incident's end to ``decide_at``. ``None`` when the counts do not reach
    ``decide_at`` yet, or when less than an hour's usual volume went missing (too little to tell a
    return from noise). With ``EXTEND_SHORTFALL`` the deficit runs on past the incident's end for as
    long as the counts stay below usual, and the return is counted from there.
    If ``require_burst`` is set, a return additionally needs one hour at ``LATE_BURST`` times
    the adjusted baseline after the shortfall.
    """
    index, values = rows.index, rows.to_numpy(dtype=float)
    if len(index) == 0 or index[-1] < pd.Timestamp(decide_at):
        return None
    first = int(index.searchsorted(pd.Timestamp(incident.start - timedelta(hours=1))))
    last = int(index.searchsorted(pd.Timestamp(incident.end)))
    stop = int(index.searchsorted(pd.Timestamp(decide_at), side="right"))

    level = _pre_level(values, first) if PRE_LEVEL else 1.0

    def gap(i: int) -> float:
        usual = expected_value(values, i)
        return 0.0 if usual is None or not np.isfinite(values[i]) else values[i] - level * usual

    gaps = [gap(i) for i in range(first, stop)]
    split = last - first + 1
    if EXTEND_SHORTFALL:
        while split < len(gaps) and gaps[split] < 0:
            split += 1
    during, after = gaps[:split], gaps[split:]
    deficit = -sum(min(g, 0.0) for g in during)
    usual = [u for i in range(first, first + split) if (u := expected_value(values, i)) is not None]
    hourly = float(np.median(usual)) if usual else 0.0
    if deficit <= 0 or deficit < hourly:
        return None
    if require_burst and not any(
        (usual_at_hour := expected_value(values, i)) is not None
        and usual_at_hour > 0
        and np.isfinite(values[i])
        and values[i] >= LATE_BURST * level * usual_at_hour
        for i in range(first + split, stop)
    ):
        return None
    return sum(after) / deficit


def _recheck_shortfall(
    incident: DetectedIncident,
    topic: str,
    lineage: LineageGraph,
    source_rows: Callable[[str], pd.Series | None] | None,
    evidence: tuple[str, ...],
) -> RecoveryPlan | None:
    """Wait ``RECHECK_AFTER`` from the incident's start, then monitor if the shortfall came back."""
    if not RECHECK or source_rows is None or not shortfall_only(incident, topic, lineage):
        return None
    rows = source_rows(topic)
    decide_at = incident.start + RECHECK_AFTER
    returned = (
        None
        if rows is None
        else returned_fraction(rows, incident, decide_at, require_burst=RECHECK_REQUIRES_BURST)
    )
    if returned is None or returned < RETURNED:
        return None
    return monitor_plan(
        incident,
        topic,
        evidence,
        rationale=f"{topic} sent fewer records than usual, and {returned:.0%} of them arrived by "
        f"{decide_at:%Y-%m-%d %H:%M}: records were delayed, not lost: monitor",
    )


def _source_plan(
    incident: DetectedIncident,
    topic: str,
    lineage: LineageGraph,
    source_rows: Callable[[str], pd.Series | None] | None,
    evidence: tuple[str, ...],
) -> RecoveryPlan | None:
    """A monitor plan when the source's records were re-sent, or delayed and have arrived."""
    if rationale := _source_recovered(incident, topic, lineage):
        return monitor_plan(incident, topic, evidence, rationale=rationale)
    return _recheck_shortfall(incident, topic, lineage, source_rows, evidence)


def source_of(task_node: str, lineage: LineageGraph) -> str | None:
    """The one source a task reads, directly or through bronze; ``None`` for none or several."""
    topics = {n for n in lineage.upstream(task_node) if node_kind(n) is NodeKind.TOPIC}
    return next(iter(topics)) if len(topics) == 1 else None


def _hypothesis_source_plan(
    incident: DetectedIncident,
    node: str,
    lineage: LineageGraph,
    source_rows: Callable[[str], pd.Series | None] | None,
    evidence: tuple[str, ...],
) -> RecoveryPlan | None:
    """The source's monitor plan for a source hypothesis, or (``TASK_SOURCE``) for a task that reads
    one source and did not fail."""
    kind = node_kind(node)
    if kind is NodeKind.TOPIC:
        return _source_plan(incident, node, lineage, source_rows, evidence)
    if (
        kind is not NodeKind.TASK
        or not TASK_SOURCE
        or _own(incident, node.removeprefix("task:")) & RUN_FAILED
    ):
        return None
    topic = source_of(node, lineage)
    return None if topic is None else _source_plan(incident, topic, lineage, source_rows, evidence)


def recheck_wait(incident: DetectedIncident, hypotheses: list[Hypothesis], lineage: LineageGraph) -> float:
    """Hours past the incident's end that the rule planner waits before deciding (0 if it does not)."""
    if not RECHECK or not hypotheses or hypotheses[0].confidence < CONFIDENCE_FLOOR:
        return 0.0
    top = hypotheses[0].node
    if node_kind(top) is NodeKind.TASK and TASK_SOURCE:
        failed = _own(incident, top.removeprefix("task:")) & RUN_FAILED
        top = (source_of(top, lineage) or top) if not failed else top
    if node_kind(top) is not NodeKind.TOPIC or duplicates_absorbed(incident):
        return 0.0
    if _source_recovered(incident, top, lineage) or not shortfall_only(incident, top, lineage):
        return 0.0
    return max(0.0, (incident.start + RECHECK_AFTER - incident.end).total_seconds() / 3600)


def lags_while_running(incident: DetectedIncident, task_id: str, outputs: Sequence[str]) -> bool:
    """The task's records pile up unread on its topic while its runs do not fail.

    After a crash the task resumes from its checkpoint and works the backlog off. A task that runs
    and still leaves records unread (a stuck partition, a consumer that skips work) is already doing
    what its next run would do, so the backlog does not clear by itself.
    """
    lagging = any(a.metric == CONSUMER_LAG and a.entity in outputs for a in incident.alerts)
    failing = any(a.entity == f"task:{task_id}" and a.metric in RUN_FAILED for a in incident.alerts)
    return lagging and not failing


def _catch_up_batches(alerts: Sequence[Alert]) -> set[tuple[str, datetime]]:
    """(table, hour) of every batch that was larger than usual: the backlog a resumed run reads."""
    return {
        (a.entity, a.ts)
        for a in alerts
        if a.metric in VOLUME_METRICS and a.expected is not None and a.value > a.expected
    }


def only_missing_runs(
    incident: DetectedIncident, scope: set[str] | None = None, *, catch_up: bool = False
) -> bool:
    """Every alert is what missing or late runs leave: run failures and durations, row counts,
    freshness rules, records left unread. Anything else (a column profile, rejected rows, a gold
    measure) means the data itself changed, which a rerun neither explains nor repairs.

    With ``scope``, only alerts on those entities are considered (the failed task's own lineage).
    With ``catch_up``, a repeated key counts as a missed run when it sits in a catch-up batch: once
    a crashed task resumes, hours of records arrive in one batch, so keys that normally fall into
    separate batches repeat within it and the merge collapses more of them (trial 19).
    """
    alerts = [a for a in incident.alerts if scope is None or a.entity in scope]
    batches = _catch_up_batches(alerts) if catch_up else set()

    def missing_run(a: Alert) -> bool:
        return (
            a.metric in RUN_FAILED | RAN_LATE
            or a.metric in VOLUME_METRICS
            or a.metric in {CONSUMER_LAG, "late_rows"}
            or (a.metric.startswith(FRESHNESS_RULE[0]) and a.metric.endswith(FRESHNESS_RULE[1]))
            or (_repeated_key(a) and (a.entity, a.ts) in batches)
        )

    return all(missing_run(a) for a in alerts)


def task_scope(lineage: LineageGraph, task_id: str) -> set[str]:
    """A task, everything it reads from and everything built from its output."""
    node = f"task:{task_id}"
    return lineage.upstream(node) | lineage.downstream(node) | {node}


def unexplained(incident: DetectedIncident, task_id: str, lineage: LineageGraph) -> list[Alert]:
    """Alerts outside the task's lineage: nothing the task did can have caused them.

    With ``UPSTREAM_UNEXPLAINED`` the task's inputs count as outside too: a failed or misbehaving
    run cannot change what was written before it ran.
    """
    node = f"task:{task_id}"
    scope = lineage.downstream(node) | {node} if UPSTREAM_UNEXPLAINED else task_scope(lineage, task_id)
    return [a for a in incident.alerts if a.entity not in scope]


def with_remainder(
    plan: RecoveryPlan, incident: DetectedIncident, task_id: str, lineage: LineageGraph
) -> RecoveryPlan:
    """``plan`` repairs ``task_id``; escalate whatever the incident holds outside its lineage.

    Two unrelated faults can land in one incident. A repair for one of them says nothing about the
    other, so its alerts go to a human instead of being left behind by the repair.
    """
    rest = unexplained(incident, task_id, lineage)
    if not SPLIT_REMAINDER or not rest:
        return plan
    entities = sorted({a.entity for a in rest})
    reason = f"alerts outside {task_id}'s lineage are not explained by it: {', '.join(entities)}"
    return plan.model_copy(
        update={
            "rationale": f"{plan.rationale}; escalate the rest: {reason}",
            "steps": (*plan.steps, PlanStep(op="escalate", params={"reason": reason})),
        }
    )


def final_attempt_failed(incident: DetectedIncident, task_id: str) -> bool:
    """The task's final attempt failed during the incident, so an interval's output is missing."""
    return FINAL_ATTEMPT_FAILED in _own(incident, task_id)


def _own(incident: DetectedIncident, task_id: str) -> set[str]:
    return {a.metric for a in incident.alerts if a.entity == f"task:{task_id}"}


def _failed_run_plan(
    incident: DetectedIncident,
    task_id: str,
    lineage: LineageGraph,
    dag: DAG,
    now: datetime,
    evidence: tuple[str, ...],
) -> RecoveryPlan:
    """An ingest or silver task whose final attempt failed during the incident."""
    scope = task_scope(lineage, task_id) if CRASH_SCOPE or SPLIT_REMAINDER else None
    if not only_missing_runs(incident, scope, catch_up=CATCH_UP):
        return _escalate(
            incident,
            f"{task_id} failed, and data values changed too: a rerun would not repair them",
            evidence,
        )
    # Its checkpoint lets the next scheduled run resume, but that run may be hours away and nothing
    # downstream refreshes until then: rerun it now (trial 18).
    plan = rerun_plan(
        incident,
        [task_id],
        dag,
        now,
        evidence,
        f"{task_id} failed during the incident: rerun it rather than wait for its next run",
    )
    return with_remainder(plan, incident, task_id, lineage)


def plan_recovery(
    incident: DetectedIncident,
    hypotheses: list[Hypothesis],
    lineage: LineageGraph,
    lakehouse: Lakehouse,
    dag: DAG,
    now: datetime,
    source_rows: Callable[[str], pd.Series | None] | None = None,
) -> RecoveryPlan:
    """``source_rows(topic)`` gives the hourly records read from a source, so a shortfall can be
    re-checked once held-back records would have arrived; without it, a shortfall is escalated."""
    if not hypotheses or hypotheses[0].confidence < CONFIDENCE_FLOOR:
        return _escalate(
            incident,
            "root cause unclear: no hypothesis above the confidence floor",
            tuple(h.node for h in hypotheses[:3]),
        )
    top = hypotheses[0]
    evidence = (f"top hypothesis {top.node} ({top.confidence:.0%})", *top.evidence)
    kind = node_kind(top.node)
    # Whatever the guessed cause, these alerts show no damage: only repeated keys, which the merge
    # collapsed before anything downstream read them.
    if duplicates_absorbed(incident):
        return monitor_plan(
            incident,
            top.node,
            evidence,
            rationale="every alert is a repeated key that the silver merge collapsed, and nothing downstream "
            "changed: monitor",
        )
    if plan := _hypothesis_source_plan(incident, top.node, lineage, source_rows, evidence):
        return plan
    if kind is not NodeKind.TASK:
        what = "source data problem" if kind is NodeKind.TOPIC else "shared compute problem"
        return _escalate(incident, f"{what} at {top.node}: needs a fix outside the platform", evidence)
    task_id = top.node.removeprefix("task:")
    task = dag.task(task_id)
    if task_id.startswith("silver_") and any("outputs or descendants abnormal" in e for e in top.evidence):
        table = next(o for o in task.outputs if not o.endswith("_quarantine"))
        objection = rebuild_objection(incident, table)
        if objection is not None:
            return _escalate(incident, f"not rebuilding {table}: {objection}", evidence)
        plan = rebuild_plan(incident, task_id, lineage, lakehouse, dag, now, evidence)
        if plan is None:
            return _escalate(incident, f"no snapshot of {table} from before the incident", evidence)
        return with_remainder(plan, incident, task_id, lineage)
    if task_id.startswith("gold_"):
        # A gold model recomputes whole intervals: rerun only what a failed run left missing.
        own = _own(incident, task_id)
        if FINAL_ATTEMPT_FAILED in own:
            plan = rerun_plan(
                incident,
                [task_id],
                dag,
                now,
                evidence,
                f"{task_id} failed during the incident: recompute the dates it missed",
            )
            return with_remainder(plan, incident, task_id, lineage)
        if own & RAN_LATE:
            return monitor_plan(
                incident, task_id, evidence, rationale=f"{task_id} ran late but finished: monitor"
            )
        return _escalate(
            incident, f"{task_id} did not fail: recomputing it is not known to repair this", evidence
        )
    if lags_while_running(incident, task_id, task.outputs):
        return _escalate(
            incident,
            f"{task_id} runs but leaves records on its topic unread: the backlog will not clear on "
            f"its next run",
            evidence,
        )
    if final_attempt_failed(incident, task_id):
        return _failed_run_plan(incident, task_id, lineage, dag, now, evidence)
    # Ingest and silver tasks resume from their checkpoints on the next run: nothing to repair.
    return monitor_plan(incident, task_id, evidence)


def candidate_plans(
    incident: DetectedIncident,
    hypotheses: list[Hypothesis],
    lineage: LineageGraph,
    lakehouse: Lakehouse,
    dag: DAG,
    now: datetime,
    proposed_by: str,
) -> dict[str, RecoveryPlan]:
    """Every concrete plan worth considering for the top hypotheses, keyed by a short option id.

    Built deterministically, so whoever chooses among them (an LLM, a person) cannot invent tables,
    snapshots or operations: they can only pick one of these.
    """
    escalation = _escalate(incident, "hand to an engineer with the evidence", ())
    options = {"escalate": escalation.model_copy(update={"proposed_by": proposed_by})}
    for h in hypotheses[:3]:
        if node_kind(h.node) is not NodeKind.TASK:
            continue
        task_id = h.node.removeprefix("task:")
        ev = (f"hypothesis {h.node} ({h.confidence:.0%})",)
        options[f"monitor:{task_id}"] = monitor_plan(incident, task_id, ev, proposed_by)
        gold = [task_id] if task_id.startswith("gold_") else _gold_downstream(lineage, h.node)
        if task_id.startswith("gold_") or gold:
            reruns = gold if task_id.startswith("gold_") else [task_id, *gold]
            options[f"rerun:{task_id}"] = rerun_plan(
                incident,
                reruns,
                dag,
                now,
                ev,
                f"rerun {', '.join(reruns)} for the incident's dates",
                proposed_by,
            )
        if task_id.startswith("silver_"):
            rebuilt = rebuild_plan(incident, task_id, lineage, lakehouse, dag, now, ev, proposed_by)
            if rebuilt is not None:
                options[f"rebuild:{task_id}"] = rebuilt
    return options
