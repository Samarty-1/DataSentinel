"""Turns metric series into calibrated alerts.

Calibration uses a window that precedes everything scored (the platform's fault-free baseline period,
threat T-08). For each detector, scores from every series in that window are pooled and the
threshold is the quantile matching a target false-alert rate per series-hour. Optionally each series
also gets its own threshold, 1.25 x the 99th percentile of its own calibration scores, so a naturally
noisy series cannot dominate the alert stream; the effective threshold is the larger of the two. A
percentile rather than the maximum keeps one anomaly inside the calibration window from raising the
threshold enough to hide the next one (threat T-08).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from datasentinel.contracts import Alert, Severity
from datasentinel.core.clock import ensure_utc
from datasentinel.core.ids import stable_id
from datasentinel.detection.detectors import DETECTORS, scale_floor, transform_for
from datasentinel.storage import OperationalStore

# Metrics that describe the platform's own bookkeeping rather than data or pipeline health.
IGNORED_METRICS = ("rule_failed.", "partitions_touched")
PER_SERIES_MARGIN = 1.25
# Frozen on the tune campaign before held-out scoring (docs/research/TRIALS.md, trial 6).
PRIMARY_DETECTORS: tuple[str, ...] = ("seasonal_robust_z",)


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

    def threshold(self, key: tuple[str, str]) -> float:
        return max(self.pooled_threshold, self.per_series.get(key, 0.0))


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
    ) -> None:
        unknown = set(detectors) - set(DETECTORS)
        if unknown:
            raise ValueError(f"unknown detectors {sorted(unknown)}")
        if not 1 <= min_votes <= len(detectors):
            raise ValueError("min_votes must be between 1 and the number of detectors")
        self.detectors = list(detectors)
        self.calibration_end = ensure_utc(calibration_end)
        self.target = false_alerts_per_series_day / 24.0
        self.per_series = per_series
        self.min_votes = min_votes
        self.calibrations: dict[str, Calibration] = {}

    def score(self, series: Sequence[Series]) -> list[ScoredSeries]:
        out = []
        for s in series:
            x = transform_for(s.metric)(s.values)
            calib = x[s.index < pd.Timestamp(self.calibration_end)]
            floor = scale_floor(calib)
            out.append(ScoredSeries(s, {d: DETECTORS[d].fn(x, floor) for d in self.detectors}))
        return out

    def fit(self, scored: Sequence[ScoredSeries]) -> None:
        cutoff = pd.Timestamp(self.calibration_end)
        for detector in self.detectors:
            pooled: list[np.ndarray] = []
            per_series: dict[tuple[str, str], float] = {}
            for item in scored:
                mask = item.series.index < cutoff
                scores = item.scores[detector][mask]
                scores = scores[np.isfinite(scores)]
                if len(scores) == 0:
                    continue
                pooled.append(scores)
                if self.per_series and len(scores) >= 48:
                    per_series[item.series.key] = PER_SERIES_MARGIN * float(np.quantile(scores, 0.99))
            all_scores = np.concatenate(pooled) if pooled else np.array([np.inf])
            threshold = float(np.quantile(all_scores, 1 - self.target))
            self.calibrations[detector] = Calibration(detector, threshold, per_series, len(all_scores))

    def alerts(self, scored: Sequence[ScoredSeries], since: datetime | None = None) -> list[Alert]:
        if not self.calibrations:
            raise RuntimeError("fit() must run before alerts()")
        start = pd.Timestamp(ensure_utc(since or self.calibration_end))
        out: list[Alert] = []
        for item in scored:
            s = item.series
            ratios = []
            for detector in self.detectors:
                threshold = self.calibrations[detector].threshold(s.key)
                ratios.append(np.nan_to_num(item.scores[detector], nan=0.0) / max(threshold, 1e-9))
            stacked = np.vstack(ratios)
            votes = (stacked > 1.0).sum(axis=0)
            strength = stacked.max(axis=0)
            hits = np.flatnonzero((votes >= self.min_votes) & (s.index >= start))
            for i in hits:
                ts = s.index[i].to_pydatetime()
                best = self.detectors[int(np.argmax(stacked[:, i]))]
                expected = _expected(s.values, int(i))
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
        return out


def _expected(values: np.ndarray, i: int, days: int = 7) -> float | None:
    lags = [i - 24 * d for d in range(1, days + 1) if i - 24 * d >= 0]
    past = values[lags] if lags else np.array([])
    past = past[np.isfinite(past)]
    return float(np.median(past)) if len(past) else None


def hours(n: int) -> timedelta:
    return timedelta(hours=n)
