"""Deterministic recovery planner: the non-LLM baseline that agents are compared against.

Maps the top root-cause hypothesis of an incident to a conservative plan. It only proposes actions
whose effect it can verify; everything else is escalated with the evidence.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pyarrow.compute as pc

from datasentinel.core.ids import stable_id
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


def plan_recovery(
    incident: DetectedIncident,
    hypotheses: list[Hypothesis],
    lineage: LineageGraph,
    lakehouse: Lakehouse,
    dag: DAG,
    now: datetime,
) -> RecoveryPlan:
    if not hypotheses or hypotheses[0].confidence < CONFIDENCE_FLOOR:
        return _escalate(
            incident,
            "root cause unclear: no hypothesis above the confidence floor",
            tuple(h.node for h in hypotheses[:3]),
        )
    top = hypotheses[0]
    evidence = (f"top hypothesis {top.node} ({top.confidence:.0%})", *top.evidence)
    kind = node_kind(top.node)
    if kind is not NodeKind.TASK:
        what = "source data problem" if kind is NodeKind.TOPIC else "shared compute problem"
        return _escalate(incident, f"{what} at {top.node}: needs a fix outside the platform", evidence)
    task_id = top.node.removeprefix("task:")
    task = dag.task(task_id)
    # Last full hour before the incident's first alert (alerts are stamped at hour end).
    interval = (incident.start - dag.schedule).replace(minute=0, second=0, microsecond=0)
    affected = _days(incident.start - timedelta(hours=2), now)
    downstream = sorted(
        t.removeprefix("task:") for t in lineage.downstream(top.node) if t.startswith("task:")
    )
    if task_id.startswith("silver_") and any("outputs or descendants abnormal" in e for e in top.evidence):
        table = next(o for o in task.outputs if not o.endswith("_quarantine"))
        snapshot = last_good_snapshot(lakehouse, table, incident.start - timedelta(hours=2))
        if snapshot is None:
            return _escalate(incident, f"no snapshot of {table} from before the incident", evidence)
        rerun = [task_id, *[t for t in downstream if t.startswith("gold_")]]
        return RecoveryPlan(
            plan_id=stable_id("plan", incident.incident_id, "rebuild", table)[:32],
            incident_id=incident.incident_id,
            proposed_by="rule-planner",
            rationale=f"{task_id} wrote abnormal output from normal input: restore {table} to before the "
            f"incident and rebuild it and its gold models from bronze",
            evidence=evidence,
            steps=(
                PlanStep(op="rollback_table", params={"table": table, "snapshot_id": snapshot}),
                PlanStep(
                    op="rerun_tasks",
                    params={
                        "task_ids": rerun,
                        "interval_start": interval.isoformat(),
                        "dates": [d.isoformat() for d in affected],
                    },
                ),
            ),
            checks=_band_checks(lakehouse, table, affected, snapshot),
        )
    if task_id.startswith("gold_"):
        return RecoveryPlan(
            plan_id=stable_id("plan", incident.incident_id, "rerun", task_id)[:32],
            incident_id=incident.incident_id,
            proposed_by="rule-planner",
            rationale=f"{task_id} failed during the incident: recompute the dates it missed",
            evidence=evidence,
            steps=(
                PlanStep(
                    op="rerun_tasks",
                    params={
                        "task_ids": [task_id],
                        "interval_start": interval.isoformat(),
                        "dates": [d.isoformat() for d in affected],
                    },
                ),
            ),
        )
    # Ingest and silver tasks resume from their checkpoints on the next run: nothing to repair.
    return RecoveryPlan(
        plan_id=stable_id("plan", incident.incident_id, "none", task_id)[:32],
        incident_id=incident.incident_id,
        proposed_by="rule-planner",
        rationale=f"{task_id} resumes from its checkpoint on the next run; monitor that the backlog clears",
        evidence=evidence,
        steps=(PlanStep(op="none"),),
    )
