"""Explainable health model.

Each node's health is a list of *signals*. A signal is one measured value (read from the metrics
store, with the metric it came from), the threshold it was compared to, and the resulting status. The
node score is derived from the statuses and labelled as derived; it never replaces the measurements.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from datasentinel.contracts import MetricPoint
from datasentinel.storage import OperationalStore


class SignalStatus(StrEnum):
    OK = "ok"
    WARN = "warn"
    FAIL = "fail"
    UNKNOWN = "unknown"


_SCORE = {SignalStatus.OK: 1.0, SignalStatus.WARN: 0.5, SignalStatus.FAIL: 0.0}


@dataclass(frozen=True)
class Threshold:
    """``warn``/``fail`` bounds on a metric; values above them (or below, if ``lower_is_bad``) trip."""

    metric: str
    label: str
    unit: str
    warn: float
    fail: float
    lower_is_bad: bool = False

    def status(self, value: float) -> SignalStatus:
        if self.lower_is_bad:
            return (
                SignalStatus.FAIL
                if value < self.fail
                else SignalStatus.WARN
                if value < self.warn
                else SignalStatus.OK
            )
        return (
            SignalStatus.FAIL
            if value > self.fail
            else SignalStatus.WARN
            if value > self.warn
            else SignalStatus.OK
        )


@dataclass(frozen=True)
class Signal:
    label: str
    metric: str
    measured: float | None
    unit: str
    warn: float
    fail: float
    status: SignalStatus
    measured_at: datetime | None


@dataclass(frozen=True)
class NodeHealth:
    entity: str
    signals: tuple[Signal, ...]

    @property
    def score(self) -> float | None:
        """Derived: mean of signal scores (ok 1, warn 0.5, fail 0), ignoring unknown signals."""
        known = [_SCORE[s.status] for s in self.signals if s.status is not SignalStatus.UNKNOWN]
        return sum(known) / len(known) if known else None

    @property
    def status(self) -> SignalStatus:
        statuses = {s.status for s in self.signals}
        for level in (SignalStatus.FAIL, SignalStatus.WARN, SignalStatus.OK):
            if level in statuses:
                return level
        return SignalStatus.UNKNOWN


BRONZE = (
    Threshold("dlq_rate", "dead-letter rate", "fraction", warn=0.01, fail=0.05),
    Threshold("consumer_lag", "consumer lag", "records", warn=1, fail=5_000),
)
SILVER = (Threshold("quarantine_rate", "quarantine rate", "fraction", warn=0.01, fail=0.05),)
TASK = (
    Threshold("failed", "final attempt failed", "bool", warn=0.5, fail=0.5),
    Threshold("attempts", "attempts used", "count", warn=1, fail=3),
)


def thresholds_for(entity: str, metrics: Iterable[str]) -> list[Threshold]:
    if entity.startswith("bronze."):
        base = list(BRONZE)
    elif entity.startswith("silver."):
        base = list(SILVER)
    elif entity.startswith("task:"):
        base = list(TASK)
    else:
        base = []
    # Rule measurements carry their own pass/fail flag; surface both the value and the verdict.
    for metric in metrics:
        if metric.startswith("rule_failed."):
            base.append(
                Threshold(metric, metric.removeprefix("rule_failed.") + " rule", "bool", warn=0.5, fail=0.5)
            )
    return base


def assess_health(
    store: OperationalStore, at: datetime, lookback: timedelta = timedelta(hours=3)
) -> list[NodeHealth]:
    """Health of every entity with metrics in ``(at - lookback, at]``, from its latest measurements."""
    recent = store.metrics(since=at - lookback, until=at + timedelta(microseconds=1))
    latest: dict[tuple[str, str], MetricPoint] = {}
    for point in recent:  # ordered by ts, so later points overwrite earlier ones
        latest[(point.entity, point.metric)] = point
    by_entity: dict[str, dict[str, MetricPoint]] = {}
    for (entity, metric), point in latest.items():
        by_entity.setdefault(entity, {})[metric] = point
    out = []
    for entity in sorted(by_entity):
        points = by_entity[entity]
        signals = []
        for threshold in thresholds_for(entity, points):
            found = points.get(threshold.metric)
            if found is None:
                signals.append(
                    Signal(
                        threshold.label,
                        threshold.metric,
                        None,
                        threshold.unit,
                        threshold.warn,
                        threshold.fail,
                        SignalStatus.UNKNOWN,
                        None,
                    )
                )
                continue
            signals.append(
                Signal(
                    threshold.label,
                    threshold.metric,
                    found.value,
                    threshold.unit,
                    threshold.warn,
                    threshold.fail,
                    threshold.status(found.value),
                    found.ts,
                )
            )
        if signals:
            out.append(NodeHealth(entity, tuple(signals)))
    return out
