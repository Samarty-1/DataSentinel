"""Task failure prediction (phase 6 item, built in phase 12): will a task fail in the next hour?

The inputs are operational telemetry only: per-task ``failed``, ``attempts``, ``duration_s`` and
``finish_delay_s`` series, plus platform-wide counts at the same hour. The label is the task's own
``failed`` value one hour later. Ground truth about injected faults is never used, so the model
could be trained the same way on a real platform's run history.

Features for task *k* at hour *t*:

- its own failed and attempts at *t*;
- duration and finish delay at *t* as robust z against the task's calibration window;
- the share of tasks that failed and that retried at *t*;
- the hour of day (sine, cosine).

The model is a logistic regression. It is compared with persistence ("fails next hour if it failed
this hour") and with the base rate.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, roc_auc_score
from sklearn.pipeline import Pipeline, make_pipeline
from sklearn.preprocessing import StandardScaler

from datasentinel.detection.engine import Series

FEATURES = (
    "failed",
    "attempts",
    "duration_z",
    "delay_z",
    "share_failed",
    "share_retrying",
    "hour_sin",
    "hour_cos",
)


@dataclass(frozen=True)
class FailureData:
    x: np.ndarray
    y: np.ndarray
    task: np.ndarray
    ts: np.ndarray


def _robust_z(values: np.ndarray, calib: np.ndarray) -> np.ndarray:
    finite = calib[np.isfinite(calib)]
    if len(finite) == 0:
        return np.zeros_like(values)
    median = float(np.median(finite))
    mad = max(float(np.median(np.abs(finite - median))), 1e-6 + 0.01 * abs(median))
    return np.nan_to_num((values - median) / mad, nan=0.0)


def failure_dataset(series: Sequence[Series], calibration_end: datetime) -> FailureData:
    """One row per (task, hour) after calibration that has a next-hour label."""
    by_task: dict[str, dict[str, Series]] = defaultdict(dict)
    for s in series:
        if s.entity.startswith("task:"):
            by_task[s.entity][s.metric] = s
    tasks = sorted(t for t, m in by_task.items() if "failed" in m)
    if not tasks:
        return FailureData(np.empty((0, len(FEATURES))), np.empty(0), np.empty(0), np.empty(0))
    index = by_task[tasks[0]]["failed"].index
    calib = np.asarray(index < pd.Timestamp(calibration_end))

    def get(task: str, metric: str) -> np.ndarray:
        s = by_task[task].get(metric)
        return s.values if s is not None else np.full(len(index), np.nan)

    failed = np.vstack([np.nan_to_num(get(t, "failed"), nan=0.0) for t in tasks])
    attempts = np.vstack([np.nan_to_num(get(t, "attempts"), nan=1.0) for t in tasks])
    share_failed = failed.mean(axis=0)
    share_retrying = (attempts > 1).mean(axis=0)
    hours = index.hour.to_numpy()
    rows, labels, names, stamps = [], [], [], []
    for k, task in enumerate(tasks):
        duration = np.log1p(np.nan_to_num(get(task, "duration_s"), nan=0.0))
        delay = np.log1p(np.nan_to_num(get(task, "finish_delay_s"), nan=0.0))
        cols = np.column_stack(
            [
                failed[k],
                attempts[k],
                _robust_z(duration, duration[calib]),
                _robust_z(delay, delay[calib]),
                share_failed,
                share_retrying,
                np.sin(2 * np.pi * hours / 24),
                np.cos(2 * np.pi * hours / 24),
            ]
        )
        usable = np.flatnonzero(~calib[:-1])
        rows.append(cols[usable])
        labels.append(failed[k][usable + 1])
        names += [task] * len(usable)
        stamps.append(index[usable].to_numpy())
    return FailureData(np.vstack(rows), np.concatenate(labels), np.asarray(names), np.concatenate(stamps))


@dataclass
class FailurePredictor:
    model: Pipeline

    @classmethod
    def fit(cls, data: FailureData) -> FailurePredictor:
        if len(set(data.y.tolist())) < 2:
            raise ValueError("training data needs both failures and successes")
        model = make_pipeline(StandardScaler(), LogisticRegression(C=1.0, max_iter=2000))
        model.fit(data.x, data.y)
        return cls(model)

    def predict(self, data: FailureData) -> np.ndarray:
        return np.asarray(self.model.predict_proba(data.x)[:, 1], dtype=float)


def score_predictions(y: np.ndarray, p: np.ndarray) -> dict[str, float]:
    both = len(set(y.tolist())) == 2
    return {
        "brier": float(brier_score_loss(y, np.clip(p, 0, 1))),
        "auc": float(roc_auc_score(y, p)) if both else float("nan"),
        "positives": int(y.sum()),
        "rows": len(y),
    }
