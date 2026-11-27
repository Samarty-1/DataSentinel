"""Match alerts and incidents to injected faults and compute detection and RCA metrics.

Definitions (also in docs/BENCHMARK_PLAN.md):

* A fault's **window** is ``[start, end + grace)``.
* An alert is a **true positive** if it falls in some fault's window *and* its entity is the fault's
  root cause or one of its affected nodes. Every other alert after calibration is a false positive.
* A fault is **detected** if at least one true-positive alert matches it; **detection latency** is
  from the fault start to that first alert. Metrics are stamped at the end of the hour they describe,
  so one hour is the minimum possible latency.
* A detected incident is a **true incident** if any of its alerts is a true positive.
* **Top-k RCA accuracy**: for each detected fault, is its root cause among the top k hypotheses of
  the incident holding its first matching alert?
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import numpy as np

from datasentinel.contracts import Alert
from datasentinel.incidents import DetectedIncident
from datasentinel.lineage import LineageGraph
from datasentinel.rca import rank_root_causes
from datasentinel.simulation.ground_truth import FaultRecord


def relevant_entities(fault: FaultRecord) -> set[str]:
    return {fault.root_cause, *fault.affected_nodes}


def matches(alert: Alert, fault: FaultRecord, grace: timedelta) -> bool:
    return fault.start <= alert.ts < fault.end + grace and alert.entity in relevant_entities(fault)


@dataclass
class FaultOutcome:
    fault: FaultRecord
    detected: bool
    latency_hours: float | None
    first_alert: Alert | None
    rca_rank: dict[str, int | None] = field(default_factory=dict)


@dataclass
class DetectionReport:
    alerts: int
    true_positive_alerts: int
    incidents: int
    true_incidents: int
    faults: int
    detected_faults: int
    series: int
    eval_days: float
    outcomes: list[FaultOutcome]

    @property
    def alert_precision(self) -> float:
        return self.true_positive_alerts / self.alerts if self.alerts else float("nan")

    @property
    def incident_precision(self) -> float:
        return self.true_incidents / self.incidents if self.incidents else float("nan")

    @property
    def recall(self) -> float:
        return self.detected_faults / self.faults if self.faults else float("nan")

    @property
    def false_alerts_per_series_day(self) -> float:
        fp = self.alerts - self.true_positive_alerts
        return fp / (self.series * self.eval_days) if self.series and self.eval_days else float("nan")

    @property
    def false_incidents_per_day(self) -> float:
        return (self.incidents - self.true_incidents) / self.eval_days if self.eval_days else float("nan")

    @property
    def median_latency_hours(self) -> float:
        lat = [o.latency_hours for o in self.outcomes if o.latency_hours is not None]
        return float(np.median(lat)) if lat else float("nan")

    def top_k(self, method: str, k: int) -> float:
        ranked = [o for o in self.outcomes if o.detected]
        if not ranked:
            return float("nan")
        hits = sum(1 for o in ranked if (r := o.rca_rank.get(method)) is not None and r <= k)
        return hits / len(ranked)


def score(
    alerts: Sequence[Alert],
    incidents: Sequence[DetectedIncident],
    faults: Sequence[FaultRecord],
    lineage: LineageGraph,
    *,
    series: int,
    eval_start: datetime,
    eval_end: datetime,
    grace: timedelta = timedelta(hours=12),
    methods: Sequence[str] = ("earliest", "coverage", "pagerank", "evidence"),
) -> DetectionReport:
    # Only faults that began inside the evaluated period count (a campaign may still be running).
    faults = [f for f in faults if eval_start <= f.start < eval_end]
    tp_ids = {a.alert_id for a in alerts if any(matches(a, f, grace) for f in faults)}
    incident_of = {a.alert_id: inc for inc in incidents for a in inc.alerts}
    outcomes = []
    for fault in faults:
        hits = sorted((a for a in alerts if matches(a, fault, grace)), key=lambda a: a.ts)
        if not hits:
            outcomes.append(FaultOutcome(fault, False, None, None))
            continue
        first = hits[0]
        latency = (first.ts - fault.start).total_seconds() / 3600
        outcome = FaultOutcome(fault, True, latency, first)
        incident = incident_of.get(first.alert_id)
        if incident is not None:
            for method in methods:
                nodes = [h.node for h in rank_root_causes(incident, lineage, method)]
                outcome.rca_rank[method] = (
                    nodes.index(fault.root_cause) + 1 if fault.root_cause in nodes else None
                )
        outcomes.append(outcome)
    true_incidents = sum(1 for inc in incidents if any(a.alert_id in tp_ids for a in inc.alerts))
    days = (eval_end - eval_start).total_seconds() / 86_400
    return DetectionReport(
        alerts=len(alerts),
        true_positive_alerts=len(tp_ids),
        incidents=len(incidents),
        true_incidents=true_incidents,
        faults=len(faults),
        detected_faults=sum(1 for o in outcomes if o.detected),
        series=series,
        eval_days=days,
        outcomes=outcomes,
    )


def bootstrap_ci(
    values: Sequence[float], *, n: int = 2000, seed: int = 0, level: float = 0.95
) -> tuple[float, float]:
    """Percentile bootstrap CI of the mean over faults (each value is one fault's 0/1 or metric)."""
    data = np.asarray([v for v in values if not math.isnan(v)], dtype=float)
    if len(data) == 0:
        return (float("nan"), float("nan"))
    rng = np.random.default_rng(seed)
    means = rng.choice(data, size=(n, len(data)), replace=True).mean(axis=1)
    alpha = (1 - level) / 2
    return float(np.quantile(means, alpha)), float(np.quantile(means, 1 - alpha))
