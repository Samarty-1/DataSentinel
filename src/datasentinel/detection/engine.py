"""Turns metric series into calibrated alerts.

Calibration uses a window that precedes everything scored (the platform's fault-free baseline period,
threat T-08). For each detector, scores from every series in that window are pooled and the
threshold is the quantile matching a target false-alert rate per series-hour. Optionally each series
also gets its own threshold, 1.25 x the 99th percentile of its own calibration scores, so a naturally
noisy series cannot dominate the alert stream; the effective threshold is the larger of the two. A
percentile rather than the maximum keeps one anomaly inside the calibration window from raising the
threshold enough to hide the next one (threat T-08).

Per-series budgets add up: with a few hundred series, even 0.05 false alerts per series-day is many
false incidents per day for the platform. With ``incidents_per_day`` set, every threshold is also
scaled by one platform-wide multiplier, the smallest that keeps the estimated false-incident rate on
the calibration window within that budget. The estimate is leave-one-day-out: each scored calibration
day is judged against thresholds fitted on the other days, so it is out of sample. Incidents are
approximated as time clusters of alerts (gap at most ``incident_gap``); grouping by lineage splits
some clusters, so the estimate is a lower bound on what grouping would produce.

On the tune campaigns that estimate came out about twice the false-incident rate measured after the
warm-up (trial 14): the warm-up is noisier than what follows, and three weeks hold too few false
incidents to estimate a rate of a few per week. ``threshold_multiplier`` instead fixes the
platform-wide multiplier, chosen on labelled tune campaigns like the detector itself.

A column profile is a statistic of one batch, and a statistic of fewer rows varies more: its noise
grows about as one over the square root of the row count. Hourly batches shrink about fivefold
overnight, so with ``batch_weighting`` the score of a column profile is multiplied by
``sqrt(rows / typical rows)`` when its batch is smaller than the typical calibration batch, and left
alone otherwise. ``inhibitions`` drop alerts that only repeat another alert (``inhibition``).

Row counts follow a strong daily cycle, so against the last two days a sustained partial drop in
volume looks like an ordinary quiet hour. ``volume_detectors`` adds detectors that run only on
row and record counts (``VOLUME_METRICS``), such as a comparison with the same hours on earlier
days. They are calibrated like any detector, with a pooled threshold over the volume series
alone, and a series alerts when any of its detectors does. With ``volume_own_thresholds`` each
volume series uses its own threshold for them where it has one: the pooled threshold is set by the
noisiest volume series and hides drops on the steadier ones.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd

from datasentinel.contracts import Alert, Severity
from datasentinel.core.clock import ensure_utc
from datasentinel.core.ids import stable_id
from datasentinel.detection.detectors import DETECTORS, scale_floor, step_floor, transform_for
from datasentinel.detection.inhibition import Inhibition, default_inhibitions, freshness_metrics, inhibit
from datasentinel.storage import OperationalStore

# Metrics that describe the platform's own bookkeeping rather than data or pipeline health.
IGNORED_METRICS = ("rule_failed.", "partitions_touched")
PER_SERIES_MARGIN = 1.25
# Frozen on tune2 by the rule fixed in trial 9, before heldout2 was scored (TRIALS.md, trial 12).
# Trial 6 (first campaign pair) had frozen seasonal_robust_z.
PRIMARY_DETECTORS: tuple[str, ...] = ("rolling_z",)
# Platform-wide false-incident budget of the primary configuration (None: per-series budget only).
# No budgeted config reached the 0.90 recall gate on tune2, so the primary has none.
PRIMARY_INCIDENTS_PER_DAY: float | None = None
# Trial 22: a stepped batch quantile's typical step is its minimum scale (detectors.step_floor).
STEP_FLOOR = True
# Trial 27: an hour is not alerted when the series reached at least as extreme a value at the same
# hour of day on at least SAME_HOUR_SEEN of the previous SAME_HOUR_DAYS days. Daily patterns (an
# evening restock moving a batch median, records ageing overnight) are then normal for their hour,
# while one earlier anomaly at that hour cannot hide a new one.
SAME_HOUR_GATE = True
SAME_HOUR_DAYS = 14
SAME_HOUR_SEEN = 2
# Trial 33: a freshness rule measures minutes since the table's newest event. Pipelines run hourly,
# so a lag under half a run interval means the latest run delivered data and only its last minutes
# were quiet: not a freshness problem, however unusual for the hour. Such hours are not alerted.
# A negative lag (events stamped in the future) and any lag of half an hour or more still are.
FRESHNESS_FLOOR = False
FRESHNESS_FLOOR_MINUTES = 30.0
FRESHNESS_METRICS = freshness_metrics()

# Fixed platform-wide threshold multiplier of the primary configuration, chosen by the trial 14 rule
# on tune2r and tune3 (docs/research/TRIALS.md) before heldout3 was scored.
PRIMARY_THRESHOLD_MULTIPLIER: float = 1.5
# Batch-size weighting of column-profile scores and symptom inhibition in the primary, both chosen
# by the trial 15 rule (scripts/select_trial15.py) on tune2r, tune3, heldout3 and tune4 before
# heldout4 was scored: rolling_z_bwi_x1.5.
PRIMARY_BATCH_WEIGHTING: bool = True
PRIMARY_INHIBIT_SYMPTOMS: bool = True
# Column profiles are statistics of a batch; this series holds the batch's row count.
BATCH_ROWS_METRIC = "profile.rows"
BATCH_STATISTIC_PREFIX = "profile."
# Row and record counts: the series that ``volume_detectors`` also score.
VOLUME_METRICS = ("records_written", "records_polled", "bronze_rows_read", "rows_valid", "profile.rows")
# Extra detectors on volume series in the primary. Chosen by the trial 16 rule on the seen campaigns
# and tune5 (scripts/select_trial16.py) before heldout5 was scored: rolling_z_bwi_x1.5_vsrw_dg.
PRIMARY_VOLUME_DETECTORS: tuple[str, ...] = ("seasonal_robust_z", "seasonal_window_z")
PRIMARY_VOLUME_OWN_THRESHOLDS: bool = False
# Candidate platform-wide threshold multipliers for the incident budget (1x to 20x, geometric).
MULTIPLIERS: tuple[float, ...] = tuple(float(round(m, 3)) for m in np.geomspace(1.0, 20.0, 41))


@dataclass(frozen=True)
class Series:
    entity: str
    metric: str
    index: pd.DatetimeIndex
    values: np.ndarray

    @property
    def key(self) -> tuple[str, str]:
        return (self.entity, self.metric)


def load_series(store: OperationalStore, until: datetime | None = None) -> list[Series]:
    """All series on a common hourly index; hours without a measurement are ``nan``."""
    points = store.metrics(until=until)
    if not points:
        return []
    frame = pd.DataFrame(
        {
            "entity": [p.entity for p in points],
            "metric": [p.metric for p in points],
            "ts": [p.ts for p in points],
            "value": [p.value for p in points],
        }
    )
    frame["ts"] = pd.to_datetime(frame["ts"], utc=True).dt.floor("h")
    wide = frame.pivot_table(index="ts", columns=["entity", "metric"], values="value", aggfunc="last")
    index = pd.date_range(wide.index.min(), wide.index.max(), freq="h", tz="UTC")
    wide = wide.reindex(index)
    out = []
    for entity, metric in wide.columns:
        if metric.startswith(IGNORED_METRICS):
            continue
        out.append(Series(entity, metric, index, wide[(entity, metric)].to_numpy(dtype=float)))
    return out


@dataclass(frozen=True)
class Calibration:
    detector: str
    pooled_threshold: float
    per_series: dict[tuple[str, str], float] = field(default_factory=dict)
    calibration_points: int = 0
    # Use a series' own threshold where it has one, and the pooled threshold only as a fallback.
    own_first: bool = False

    def threshold(self, key: tuple[str, str]) -> float:
        own = self.per_series.get(key)
        if self.own_first and own is not None:
            return own
        return max(self.pooled_threshold, own or 0.0)


@dataclass
class ScoredSeries:
    series: Series
    scores: dict[str, np.ndarray]


class AlertEngine:
    def __init__(
        self,
        detectors: Sequence[str] = ("seasonal_robust_z", "robust_z", "cusum"),
        *,
        calibration_end: datetime,
        false_alerts_per_series_day: float = 0.05,
        per_series: bool = True,
        min_votes: int = 1,
        incidents_per_day: float | None = None,
        incident_gap: timedelta = timedelta(hours=3),
        threshold_multiplier: float = 1.0,
        batch_weighting: bool = False,
        inhibitions: Sequence[Inhibition] = (),
        volume_detectors: Sequence[str] = (),
        volume_own_thresholds: bool = False,
    ) -> None:
        unknown = (set(detectors) | set(volume_detectors)) - set(DETECTORS)
        if unknown:
            raise ValueError(f"unknown detectors {sorted(unknown)}")
        if threshold_multiplier <= 0:
            raise ValueError("threshold_multiplier must be positive")
        if incidents_per_day is not None and threshold_multiplier != 1.0:
            raise ValueError("set an incident budget or a fixed threshold multiplier, not both")
        if not 1 <= min_votes <= len(detectors):
            raise ValueError("min_votes must be between 1 and the number of detectors")
        self.detectors = list(detectors)
        self.calibration_end = ensure_utc(calibration_end)
        self.false_alerts_per_series_day = false_alerts_per_series_day
        self.target = false_alerts_per_series_day / 24.0
        self.per_series = per_series
        self.min_votes = min_votes
        self.incidents_per_day = incidents_per_day
        self.threshold_multiplier = threshold_multiplier
        self.batch_weighting = batch_weighting
        self.inhibitions = tuple(inhibitions)
        self.volume_detectors = [d for d in volume_detectors if d not in self.detectors]
        self.volume_own_thresholds = volume_own_thresholds
        # Typical batch size per entity (median rows over the calibration window).
        self.batch_refs: dict[str, float] = {}
        self.incident_gap_hours = int(incident_gap.total_seconds() // 3600)
        self.calibrations: dict[str, Calibration] = {}
        # Scale floor per series, from its calibration window; kept so a saved model scores the same.
        self.floors: dict[tuple[str, str], float] = {}
        self.multiplier = 1.0
        # Estimated false incidents per day at each candidate multiplier (set when budgeting).
        self.budget_curve: dict[float, float] = {}

    def score(self, series: Sequence[Series]) -> list[ScoredSeries]:
        cutoff = pd.Timestamp(self.calibration_end)
        rows = {s.entity: s for s in series if s.metric == BATCH_ROWS_METRIC}
        out = []
        for s in series:
            x = transform_for(s.metric)(s.values)
            floor = self.floors.get(s.key)
            if floor is None:
                floor = scale_floor(x[s.index < cutoff])
                if STEP_FLOOR:
                    floor = max(floor, step_floor(s.metric, x[s.index < cutoff]))
                self.floors[s.key] = floor
            n_train = int(np.sum(s.index < cutoff))
            scores = {d: DETECTORS[d](x, floor, n_train) for d in self.detectors_for(s.metric)}
            weight = self._batch_weight(s, rows.get(s.entity), cutoff)
            if weight is not None:
                scores = {d: v * weight for d, v in scores.items()}
            out.append(ScoredSeries(s, scores))
        return out

    def detectors_for(self, metric: str) -> list[str]:
        if self.volume_detectors and metric.startswith(VOLUME_METRICS):
            return self.detectors + self.volume_detectors
        return self.detectors

    def _batch_weight(self, s: Series, rows: Series | None, cutoff: pd.Timestamp) -> np.ndarray | None:
        """Per hour, ``min(1, sqrt(rows / typical rows))`` for a column profile; ``None`` otherwise."""
        if not self.batch_weighting or rows is None or s.metric == BATCH_ROWS_METRIC:
            return None
        if not s.metric.startswith(BATCH_STATISTIC_PREFIX) or len(rows.values) != len(s.values):
            return None
        ref = self.batch_refs.get(s.entity)
        if ref is None:
            calibration = rows.values[rows.index < cutoff]
            calibration = calibration[np.isfinite(calibration)]
            ref = float(np.median(calibration)) if len(calibration) else float("nan")
            self.batch_refs[s.entity] = ref
        if not np.isfinite(ref) or ref <= 0:
            return None
        with np.errstate(invalid="ignore"):
            weight = np.sqrt(np.clip(rows.values, 0.0, None) / ref)
        return np.asarray(np.where(np.isfinite(weight), np.minimum(weight, 1.0), 1.0), dtype=float)

    def fit(self, scored: Sequence[ScoredSeries]) -> None:
        cutoff = pd.Timestamp(self.calibration_end)
        self.calibrations = self._calibrate(scored, lambda item: np.asarray(item.series.index < cutoff))
        self.multiplier = self.threshold_multiplier
        self.budget_curve = {}
        if self.incidents_per_day is not None:
            self.multiplier = self._incident_multiplier(scored, cutoff, self.incidents_per_day)

    # persistence ------------------------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        """Everything needed to score and alert exactly as this fitted engine does (JSON-safe)."""
        if not self.calibrations:
            raise RuntimeError("fit() must run before state()")
        return {
            "detectors": list(self.detectors),
            "min_votes": self.min_votes,
            "per_series": self.per_series,
            "false_alerts_per_series_day": self.false_alerts_per_series_day,
            "incidents_per_day": self.incidents_per_day,
            "threshold_multiplier": self.threshold_multiplier,
            "batch_weighting": self.batch_weighting,
            "batch_refs": sorted([e, v] for e, v in self.batch_refs.items()),
            "volume_detectors": list(self.volume_detectors),
            "volume_own_thresholds": self.volume_own_thresholds,
            "inhibitions": [
                [i.entity, i.metric, i.source, i.window.total_seconds() / 3600] for i in self.inhibitions
            ],
            "incident_gap_hours": self.incident_gap_hours,
            "calibration_end": self.calibration_end.isoformat(),
            "multiplier": self.multiplier,
            "floors": sorted([e, m, v] for (e, m), v in self.floors.items()),
            "calibrations": {
                d: {
                    "pooled_threshold": c.pooled_threshold,
                    "calibration_points": c.calibration_points,
                    "own_first": c.own_first,
                    "per_series": sorted([e, m, v] for (e, m), v in c.per_series.items()),
                }
                for d, c in self.calibrations.items()
            },
        }

    @classmethod
    def from_state(cls, state: dict[str, Any]) -> AlertEngine:
        engine = cls(
            tuple(state["detectors"]),
            calibration_end=datetime.fromisoformat(state["calibration_end"]),
            false_alerts_per_series_day=state["false_alerts_per_series_day"],
            per_series=state["per_series"],
            min_votes=state["min_votes"],
            incidents_per_day=state["incidents_per_day"],
            incident_gap=timedelta(hours=state["incident_gap_hours"]),
            # Models saved before the option existed had none.
            threshold_multiplier=float(state.get("threshold_multiplier", 1.0)),
            batch_weighting=bool(state.get("batch_weighting", False)),
            inhibitions=tuple(
                Inhibition(e, m, src, timedelta(hours=float(h)))
                for e, m, src, h in state.get("inhibitions", [])
            ),
            volume_detectors=tuple(state.get("volume_detectors", [])),
            volume_own_thresholds=bool(state.get("volume_own_thresholds", False)),
        )
        engine.batch_refs = {e: float(v) for e, v in state.get("batch_refs", [])}
        engine.multiplier = float(state["multiplier"])
        engine.floors = {(e, m): float(v) for e, m, v in state["floors"]}
        engine.calibrations = {
            d: Calibration(
                d,
                float(c["pooled_threshold"]),
                {(e, m): float(v) for e, m, v in c["per_series"]},
                int(c["calibration_points"]),
                bool(c.get("own_first", False)),
            )
            for d, c in state["calibrations"].items()
        }
        return engine

    def _calibrate(
        self, scored: Sequence[ScoredSeries], include: Callable[[ScoredSeries], np.ndarray]
    ) -> dict[str, Calibration]:
        out = {}
        for detector in self.detectors + self.volume_detectors:
            pooled: list[np.ndarray] = []
            per_series: dict[tuple[str, str], float] = {}
            for item in scored:
                if detector not in item.scores:
                    continue
                scores = item.scores[detector][include(item)]
                scores = scores[np.isfinite(scores)]
                if len(scores) == 0:
                    continue
                pooled.append(scores)
                if self.per_series and len(scores) >= 48:
                    per_series[item.series.key] = PER_SERIES_MARGIN * float(np.quantile(scores, 0.99))
            if not pooled:  # nothing scored in the window yet: never alert rather than guess
                out[detector] = Calibration(detector, float("inf"), per_series, 0)
                continue
            all_scores = np.concatenate(pooled)
            threshold = float(np.quantile(all_scores, 1 - self.target))
            own_first = self.volume_own_thresholds and detector in self.volume_detectors
            out[detector] = Calibration(detector, threshold, per_series, len(all_scores), own_first)
        return out

    def _ratios(self, item: ScoredSeries, calibrations: dict[str, Calibration]) -> np.ndarray:
        """Score / threshold per detector (rows) and hour (columns)."""
        rows = []
        for detector in self.detectors_for(item.series.metric):
            threshold = calibrations[detector].threshold(item.series.key)
            rows.append(np.nan_to_num(item.scores[detector], nan=0.0) / max(threshold, 1e-9))
        return np.vstack(rows)

    def _critical(self, item: ScoredSeries, calibrations: dict[str, Calibration]) -> np.ndarray:
        """Per hour, the largest multiplier at which the series would still alert (k-of-n votes)."""
        return np.asarray(np.sort(self._ratios(item, calibrations), axis=0)[-self.min_votes], dtype=float)

    def _incident_multiplier(
        self, scored: Sequence[ScoredSeries], cutoff: pd.Timestamp, budget: float
    ) -> float:
        if not scored:
            return 1.0
        index = scored[0].series.index
        calib = np.asarray(index < cutoff)
        has_score = np.zeros(len(index), dtype=bool)
        for item in scored:
            for values in item.scores.values():
                has_score |= np.isfinite(values)
        usable = calib & has_score
        day_of = np.asarray(index.normalize())
        days = sorted(set(day_of[usable]))
        if len(days) < 3:
            raise ValueError("an incident budget needs at least 3 scored calibration days")
        peak = np.zeros(len(index))
        for day in days:
            held = usable & (day_of == day)
            train = calib & ~held
            fold = self._calibrate(scored, lambda _item: train)  # noqa: B023 - used immediately
            for item in scored:
                peak[held] = np.maximum(peak[held], self._critical(item, fold)[held])
        for k in MULTIPLIERS:
            hits = np.flatnonzero(usable & (peak > k))
            clusters = 0 if len(hits) == 0 else 1 + int(np.sum(np.diff(hits) > self.incident_gap_hours))
            self.budget_curve[k] = clusters / len(days)
        return next((k for k in MULTIPLIERS if self.budget_curve[k] <= budget), MULTIPLIERS[-1])

    def alerts(self, scored: Sequence[ScoredSeries], since: datetime | None = None) -> list[Alert]:
        if not self.calibrations:
            raise RuntimeError("fit() must run before alerts()")
        start = pd.Timestamp(ensure_utc(since or self.calibration_end))
        out: list[Alert] = []
        for item in scored:
            s = item.series
            stacked = self._ratios(item, self.calibrations) / self.multiplier
            votes = (stacked > 1.0).sum(axis=0)
            strength = stacked.max(axis=0)
            hits = np.flatnonzero((votes >= self.min_votes) & (s.index >= start))
            for i in hits:
                if SAME_HOUR_GATE and seen_at_this_hour(s.values, int(i)):
                    continue
                if FRESHNESS_FLOOR and within_freshness_floor(s.metric, float(s.values[i])):
                    continue
                ts = s.index[i].to_pydatetime()
                best = self.detectors_for(s.metric)[int(np.argmax(stacked[:, i]))]
                expected = expected_value(s.values, int(i))
                out.append(
                    Alert(
                        alert_id=stable_id(s.entity, s.metric, ts.isoformat(), best),
                        entity=s.entity,
                        metric=s.metric,
                        ts=ts,
                        value=float(s.values[i]) if np.isfinite(s.values[i]) else float("nan"),
                        expected=expected,
                        score=float(strength[i]),
                        detector=best,
                        severity=Severity.CRITICAL if strength[i] > 3 else Severity.WARNING,
                        message=f"{s.metric} on {s.entity}: {s.values[i]:.4g} vs expected {expected}",
                    )
                )
        out.sort(key=lambda a: (a.ts, -a.score))
        return inhibit(out, self.inhibitions)


def within_freshness_floor(metric: str, value: float) -> bool:
    """Whether ``value`` is a freshness lag too short to matter (0 <= lag < ``FRESHNESS_FLOOR_MINUTES``)."""
    return metric in FRESHNESS_METRICS and 0.0 <= value < FRESHNESS_FLOOR_MINUTES


def seen_at_this_hour(values: np.ndarray, i: int, days: int | None = None, seen: int | None = None) -> bool:
    """Whether point ``i`` is no more extreme than the same hour on ``seen`` of the previous ``days`` days.

    Extreme is measured on the side of the usual level (``expected_value``) the point lies on, so a
    high value is matched only by values as high or higher. Hourly series are assumed.
    """
    days = SAME_HOUR_DAYS if days is None else days
    seen = SAME_HOUR_SEEN if seen is None else seen
    x = values[i]
    if not np.isfinite(x):
        return False
    lags = [i - 24 * d for d in range(1, days + 1) if i - 24 * d >= 0]
    past = values[lags] if lags else np.array([])
    past = past[np.isfinite(past)]
    if len(past) < seen:
        return False
    usual = float(np.median(past))
    if x == usual:
        return True
    beyond = past >= x if x > usual else past <= x
    return int(np.sum(beyond)) >= seen


def expected_value(values: np.ndarray, i: int, days: int = 7) -> float | None:
    """The usual level of point ``i``: the median of the same hour on the previous ``days`` days."""
    lags = [i - 24 * d for d in range(1, days + 1) if i - 24 * d >= 0]
    past = values[lags] if lags else np.array([])
    past = past[np.isfinite(past)]
    return float(np.median(past)) if len(past) else None


def primary_inhibitions() -> tuple[Inhibition, ...]:
    """The primary configuration's inhibitions: the packaged referential rules, if enabled."""
    return default_inhibitions() if PRIMARY_INHIBIT_SYMPTOMS else ()


def hours(n: int) -> timedelta:
    return timedelta(hours=n)
