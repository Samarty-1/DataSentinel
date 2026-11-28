"""Neural detector (phase 12): a small MLP forecaster per series, trained on the calibration window.

The forecaster predicts each hour from the same hour on the previous seven days and the previous
three hours. Its score is the absolute forecast error divided by the typical error. The model only
ever trains on calibration points, so for every scored (post-calibration) hour it uses no future
data.

The threshold must be set on errors the model has not been fitted to, or it would be too low. So
the calibration window is scored out of fold: one model trained on the first half scores the second,
and one trained on the second half scores the first. A third model trained on the whole window
scores everything after it. The out-of-fold model for the first half has seen later calibration
data, but those points only set the threshold; they are never evaluated.

Hidden layer of 16 units, L2 penalty 1e-3, Adam, a fixed seed. Chosen once and not tuned, to
compare with the statistical tier on equal terms.
"""

from __future__ import annotations

import warnings

import numpy as np
from sklearn.exceptions import ConvergenceWarning
from sklearn.neural_network import MLPRegressor

DAYS = 7
RECENT = 3
WARMUP = DAYS * 24


def _design(x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Feature rows for every hour from WARMUP on (nan where any input is missing)."""
    n = len(x)
    idx = np.arange(WARMUP, n)
    lags = [24 * d for d in range(1, DAYS + 1)] + list(range(1, RECENT + 1))
    features = np.column_stack([x[idx - lag] for lag in lags]) if len(idx) else np.empty((0, len(lags)))
    return idx, features


def _fit(features: np.ndarray, target: np.ndarray) -> MLPRegressor | None:
    ok = np.isfinite(features).all(axis=1) & np.isfinite(target)
    if ok.sum() < 48:
        return None
    model = MLPRegressor(
        hidden_layer_sizes=(16,), alpha=1e-3, max_iter=400, random_state=0, learning_rate_init=0.01
    )
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", ConvergenceWarning)
        model.fit(features[ok], target[ok])
    return model


def _predict(model: MLPRegressor | None, features: np.ndarray) -> np.ndarray:
    out = np.full(len(features), np.nan)
    if model is None or len(features) == 0:
        return out
    ok = np.isfinite(features).all(axis=1)
    if ok.any():
        out[ok] = model.predict(features[ok])
    return out


def mlp_forecast(values: np.ndarray, floor: float, n_train: int) -> np.ndarray:
    """Score each hour by its MLP forecast error; ``n_train`` leading points are the calibration."""
    x = np.asarray(values, dtype=float)
    out = np.full(len(x), np.nan)
    calib = x[:n_train]
    finite = calib[np.isfinite(calib)]
    if n_train < WARMUP + 96 or len(finite) < 96:
        return out
    centre = float(np.median(finite))
    spread = max(float(np.std(finite)), floor)
    z = (x - centre) / spread
    idx, features = _design(z)
    target = z[idx]
    in_calib = idx < n_train
    calib_rows = np.flatnonzero(in_calib)
    half = calib_rows[: len(calib_rows) // 2], calib_rows[len(calib_rows) // 2 :]
    predictions = np.full(len(idx), np.nan)
    for train_rows, score_rows in ((half[0], half[1]), (half[1], half[0])):
        model = _fit(features[train_rows], target[train_rows])
        predictions[score_rows] = _predict(model, features[score_rows])
    after = np.flatnonzero(~in_calib)
    if len(after):
        model = _fit(features[calib_rows], target[calib_rows])
        predictions[after] = _predict(model, features[after])
    error = np.abs(target - predictions)
    calib_error = error[in_calib]
    calib_error = calib_error[np.isfinite(calib_error)]
    if len(calib_error) == 0:
        return out
    typical = max(float(np.median(calib_error)), floor / spread, 1e-6)
    out[idx] = error / typical
    return out
