"""Statistical anomaly detectors for hourly metric series.

Every detector maps a series to a score per point using **only earlier points** (a strictly causal
window), so scores computed offline over a stored series equal what an online detector would have
produced at the time. Scores are unsigned: larger means more anomalous. A point gets ``nan`` until the
detector has enough history.

Detectors receive the series already transformed (see :func:`transform_for`) and a scale ``floor``
computed by the caller from the calibration window only, which precedes every scored point. Nothing
here looks at the whole series.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
import pandas as pd

from datasentinel.detection.neural import mlp_forecast

HOURS_PER_DAY = 24


def rolling_z(values: np.ndarray, floor: float, window: int = 48) -> np.ndarray:
    s = pd.Series(values)
    past = s.shift(1).rolling(window, min_periods=window // 2)
    std = past.std().to_numpy()
    return np.asarray(np.abs(s.to_numpy() - past.mean().to_numpy()) / np.maximum(std, floor), dtype=float)


def robust_z(values: np.ndarray, floor: float, window: int = 48) -> np.ndarray:
    s = pd.Series(values)
    past = s.shift(1).rolling(window, min_periods=window // 2)
    median = past.median().to_numpy()
    mad = (s.shift(1) - pd.Series(median)).abs().rolling(window, min_periods=window // 2).median().to_numpy()
    return np.asarray(0.6745 * np.abs(s.to_numpy() - median) / np.maximum(mad, floor), dtype=float)


def seasonal_robust_z(values: np.ndarray, floor: float, days: int = 7) -> np.ndarray:
    """Compare each hour with the same hour on the previous ``days`` days (median and MAD)."""
    x = values
    n = len(x)
    out = np.full(n, np.nan)
    lags = np.arange(1, days + 1) * HOURS_PER_DAY
    for i in range(lags[-1], n):
        same_hour = x[i - lags]
        same_hour = same_hour[~np.isnan(same_hour)]
        if len(same_hour) < max(3, days // 2):
            continue
        median = np.median(same_hour)
        mad = np.median(np.abs(same_hour - median))
        out[i] = 0.6745 * abs(x[i] - median) / max(mad, floor)
    return out


def seasonal_window_z(values: np.ndarray, floor: float, hours: int = 3, days: int = 7) -> np.ndarray:
    """:func:`seasonal_robust_z` on the trailing mean of the last ``hours`` points.

    Averaging a few hours shrinks hour-to-hour noise, so a shift that lasts several hours, such as a
    partial drop in volume, stands out where a single hour does not. A window with a gap is ``nan``.
    """
    mean = pd.Series(values).rolling(hours, min_periods=hours).mean().to_numpy()
    return seasonal_robust_z(mean, floor, days)


def ewma_z(values: np.ndarray, floor: float, alpha: float = 0.1, warmup: int = 24) -> np.ndarray:
    x = values
    out = np.full(len(x), np.nan)
    mean = var = None
    for i, value in enumerate(x):
        if np.isnan(value):
            continue
        if mean is None or var is None:
            mean, var = value, 0.0
            continue
        if i >= warmup:
            out[i] = abs(value - mean) / max(np.sqrt(var), floor)
        diff = value - mean
        mean += alpha * diff
        var = (1 - alpha) * (var + alpha * diff * diff)
    return out


def cusum(values: np.ndarray, floor: float, k: float = 1.0, days: int = 7, leak: float = 0.9) -> np.ndarray:
    """Two-sided leaky CUSUM on the seasonal robust residual: accumulates small persistent shifts.

    The leak bounds memory to a few hours. A classic CUSUM never forgets, so on a growing business the
    small lag of same-hour medians behind the trend accumulates without limit: on the fault-free
    baseline that produced 4x the false-alert budget, almost all in one never-ending alarm.
    """
    x = values
    n = len(x)
    out = np.full(n, np.nan)
    lags = np.arange(1, days + 1) * HOURS_PER_DAY
    high = low = 0.0
    for i in range(lags[-1], n):
        same_hour = x[i - lags]
        same_hour = same_hour[~np.isnan(same_hour)]
        if len(same_hour) < 3 or np.isnan(x[i]):
            continue
        median = np.median(same_hour)
        mad = max(np.median(np.abs(same_hour - median)) / 0.6745, floor)
        z = (x[i] - median) / mad
        high = max(0.0, leak * high + z - k)
        low = max(0.0, leak * low - z - k)
        out[i] = max(high, low)
    return out


def iqr_score(values: np.ndarray, floor: float, window: int = 72) -> np.ndarray:
    s = pd.Series(values)
    past = s.shift(1).rolling(window, min_periods=window // 2)
    q1 = past.quantile(0.25).to_numpy()
    q3 = past.quantile(0.75).to_numpy()
    iqr = np.maximum(q3 - q1, floor)
    x = s.to_numpy()
    distance = np.where(x > q3, x - q3, np.where(x < q1, q1 - x, 0.0))
    return np.asarray(distance / iqr, dtype=float)


# Metrics that are counts, sizes or durations: multiplicative noise, compared on a log scale.
_LOG_PREFIXES = (
    "rows",
    "records_",
    "bronze_rows_read",
    "duration_s",
    "finish_delay_s",
    "consumer_lag",
    "profile.rows",
    "duplicates_merged",
    "late_rows",
    "partitions_touched",
    "profile.mean.",
    "profile.p50.",
    "profile.p95.",
    "unpriced_orders",
    "negative_positions",
    "revenue_per_unit",
    "captured_per_order",
)


def transform_for(metric: str) -> Callable[[np.ndarray], np.ndarray]:
    """Log scale for count-like metrics (by name, never by looking at the data); identity otherwise."""
    if metric.startswith(_LOG_PREFIXES):
        return lambda v: np.sign(v) * np.log1p(np.abs(v))
    return lambda v: v


def scale_floor(calibration: np.ndarray) -> float:
    """Minimum scale for a series, from its calibration window only.

    Stops a flat history (MAD 0) from turning every tiny change into an infinite score.
    """
    finite = calibration[np.isfinite(calibration)]
    if len(finite) == 0:
        return 1e-3
    return float(max(1e-3, 0.05 * np.std(finite), 1e-3 * np.median(np.abs(finite))))


# Batch quantiles (order statistics) of a column: on a column of small whole numbers they move in
# steps, and can sit on one value for days (trial 22).
QUANTILE_PREFIXES = ("profile.p50.", "profile.p95.")
# A series is stepped when at least this share of calibration hours repeat the previous hour's value.
STEPPED_SHARE = 0.5


def step_floor(metric: str, calibration: np.ndarray) -> float:
    """Typical step of a stepped batch quantile, from its calibration window only; 0 otherwise.

    The median non-zero hour-to-hour change. Used as a minimum scale so one ordinary step of a
    quantile that sat still for two days does not score as a large outlier.
    """
    if not metric.startswith(QUANTILE_PREFIXES):
        return 0.0
    finite = calibration[np.isfinite(calibration)]
    if len(finite) < 48:
        return 0.0
    changes = np.abs(np.diff(finite))
    moved = changes[changes > 1e-9]
    if len(moved) == 0 or 1.0 - len(moved) / len(changes) < STEPPED_SHARE:
        return 0.0
    return float(np.median(moved))


@dataclass(frozen=True)
class Detector:
    name: str
    # (values, floor) -> scores; a trained detector also takes the number of leading calibration
    # points it may learn from: (values, floor, n_train) -> scores.
    fn: Callable[..., np.ndarray]
    family: str
    trained: bool = False

    def __call__(self, values: np.ndarray, floor: float, n_train: int) -> np.ndarray:
        return self.fn(values, floor, n_train) if self.trained else self.fn(values, floor)


DETECTORS: dict[str, Detector] = {
    d.name: d
    for d in (
        Detector("rolling_z", rolling_z, "statistical"),
        Detector("robust_z", robust_z, "statistical"),
        Detector("seasonal_robust_z", seasonal_robust_z, "statistical"),
        Detector("seasonal_window_z", seasonal_window_z, "statistical"),
        Detector("ewma", ewma_z, "statistical"),
        Detector("cusum", cusum, "statistical"),
        Detector("iqr", iqr_score, "statistical"),
        Detector("mlp_forecast", mlp_forecast, "neural", trained=True),
    )
}


def score_series(values: np.ndarray, detector: str, floor: float, n_train: int = 0) -> np.ndarray:
    return DETECTORS[detector](np.asarray(values, dtype=float), floor, n_train)
