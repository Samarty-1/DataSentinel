"""Symptom inhibition: drop an alert that only repeats a problem another alert already reported.

A referential rule measures the share of a child table's rows, over its look-back, whose parent row
is missing. When the parent table is itself broken (rows quarantined, late, dropped), its children
are orphaned for as long as the look-back still covers the gap. Every such orphan alert repeats the
parent's problem on another table. So an orphan alert is inhibited when its parent table raised an
alert within the rule's look-back before it. An orphan rate that rises while the parent is healthy
still alerts: that is a problem of the child table itself.

The parent's own upstream (its raw table, ingest and build tasks, ``parent_sources`` in the rule)
counts as the parent: a problem reported on the raw orders table orphans payments just the same,
whether or not the silver orders table alerted too (``INHIBIT_PARENT_UPSTREAM``, trial 23).

Tasks of an hour's run execute one after another, so a task's finish delay counts its wait for every
task queued before it. When one task runs long, retries or fails, every task behind it finishes late
although it ran normally; those tasks are outside its lineage, so each late finish became an incident
of its own. A finish-delay alert is inhibited when another task raised a duration, attempts or
failure alert for the same hour and the late task raised none of its own (``INHIBIT_QUEUE_WAIT``,
trial 30). A task that finishes late with nothing else wrong in its hour still alerts.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from datasentinel.contracts import Alert
from datasentinel.quality import QualityRules
from datasentinel.quality.rules import ReferentialRule

# The platform's packaged quality rules (the file the pipelines evaluate).
DEFAULT_RULES = Path(__file__).resolve().parents[1] / "pipelines" / "rules.yaml"

# Alerts upstream of the parent table also explain orphans (trial 23).
INHIBIT_PARENT_UPSTREAM = True

# A late finish behind another task's slow, retried or failed run is a queueing symptom (trial 30).
INHIBIT_QUEUE_WAIT = True
WAIT_METRIC = "finish_delay_s"
OWN_RUN_METRICS = frozenset({"duration_s", "attempts", "failed"})
TASK_PREFIX = "task:"
# With QUEUE_WAIT_EXPLAINED, a late finish is inhibited only when the other tasks' extra run time in
# that hour (duration above expected) covers the late task's extra delay; a retry or failure explains
# any wait, since its backoff is not part of a duration.
QUEUE_WAIT_EXPLAINED = True


@dataclass(frozen=True)
class Inhibition:
    """An alert on ``entity``/``metric`` is a symptom if ``source`` alerted in the ``window`` before it."""

    entity: str
    metric: str
    source: str
    window: timedelta


def referential_inhibitions(rules: QualityRules) -> tuple[Inhibition, ...]:
    out: list[Inhibition] = []
    for rule in rules.rules:
        if not isinstance(rule, ReferentialRule):
            continue
        sources = [rule.parent_table, *(rule.parent_sources if INHIBIT_PARENT_UPSTREAM else ())]
        window = timedelta(days=rule.lookback_days)
        out.extend(Inhibition(rule.table, f"rule.{rule.name}", source, window) for source in sources)
    return tuple(out)


def default_inhibitions() -> tuple[Inhibition, ...]:
    return referential_inhibitions(QualityRules.load(DEFAULT_RULES))


def inhibit(alerts: Sequence[Alert], inhibitions: Sequence[Inhibition]) -> list[Alert]:
    """``alerts`` without the ones a matching inhibition explains (order kept)."""
    if not inhibitions:
        return list(alerts)
    rules: dict[tuple[str, str], list[Inhibition]] = defaultdict(list)
    for i in inhibitions:
        rules[(i.entity, i.metric)].append(i)
    sources: dict[str, list[datetime]] = defaultdict(list)
    for a in alerts:
        sources[a.entity].append(a.ts)
    kept = []
    for a in alerts:
        if any(
            a.ts - rule.window <= ts <= a.ts
            for rule in rules.get((a.entity, a.metric), ())
            for ts in sources.get(rule.source, ())
        ):
            continue
        kept.append(a)
    return kept


def queue_wait_inhibit(alerts: Sequence[Alert]) -> list[Alert]:
    """``alerts`` without finish delays explained by another task's own-run alert in the same hour."""
    own: dict[datetime, set[str]] = defaultdict(set)
    extra: dict[tuple[datetime, str], float] = defaultdict(float)
    for a in alerts:
        if a.entity.startswith(TASK_PREFIX) and a.metric in OWN_RUN_METRICS:
            own[a.ts].add(a.entity)
            if a.metric == "duration_s":
                extra[(a.ts, a.entity)] += max(a.value - (a.expected or 0.0), 0.0)
            else:
                extra[(a.ts, a.entity)] = float("inf")

    def explained(a: Alert) -> bool:
        others = own.get(a.ts, set()) - {a.entity}
        if a.entity in own.get(a.ts, set()) or not others:
            return False
        if not QUEUE_WAIT_EXPLAINED:
            return True
        return sum(extra[(a.ts, e)] for e in others) >= a.value - (a.expected or 0.0)

    return [
        a
        for a in alerts
        if not (a.metric == WAIT_METRIC and a.entity.startswith(TASK_PREFIX) and explained(a))
    ]
