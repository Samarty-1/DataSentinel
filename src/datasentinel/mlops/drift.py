"""Drift monitoring for a fitted detector model.

Two questions, both answered without ground truth (as in production):

* **Input drift**: has the distribution of a monitored series moved away from the calibration window
  the model was fitted on? Measured per series with the population stability index (PSI) on the
  detector's own scale (log for count-like metrics), against bins taken from the calibration window.
  Conventional reading: < 0.1 stable, 0.1-0.25 moderate, > 0.25 major.
* **Output drift**: is the model alerting much more than it was calibrated to? The realised rate of
  alert clusters per day in the recent window is compared with the model's incident budget (or, for a
  model without one, the rate it produced on its own calibration days).

Growth, seasonality changes and faults all move these numbers, so the report recommends at most a
recalibration for a human to start. Nothing here changes a model.
"""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd

from datasentinel.detection import AlertEngine, Series
from datasentinel.detection.detectors import transform_for

STABLE, MAJOR = 0.1, 0.25


def psi(reference: np.ndarray, recent: np.ndarray, bins: int = 10, eps: float = 1e-4) -> float:
    """Population stability index of ``recent`` against ``reference`` (finite values only)."""
    ref = reference[np.isfinite(reference)]
    new = recent[np.isfinite(recent)]
    if len(ref) < bins or len(new) == 0:
        return float("nan")
    edges = np.unique(np.quantile(ref, np.linspace(0, 1, bins + 1)))
    if len(edges) < 2:  # a constant reference: any change at all is a full shift
        return 0.0 if np.all(new == ref[0]) else float("inf")
    edges[0], edges[-1] = -np.inf, np.inf
    expected = np.histogram(ref, edges)[0] / len(ref)
    actual = np.histogram(new, edges)[0] / len(new)
    expected = np.clip(expected, eps, None)
    actual = np.clip(actual, eps, None)
    return float(np.sum((actual - expected) * np.log(actual / expected)))


@dataclass(frozen=True)
class SeriesDrift:
    entity: str
    metric: str
    psi: float

    @property
    def level(self) -> str:
        if np.isnan(self.psi):
            return "insufficient_data"
        if self.psi > MAJOR:
            return "major"
        return "moderate" if self.psi > STABLE else "stable"


def input_drift(series: Sequence[Series], calibration_end: datetime, since: datetime) -> list[SeriesDrift]:
    out = []
    cut, start = pd.Timestamp(calibration_end), pd.Timestamp(since)
    for s in series:
        x = transform_for(s.metric)(s.values)
        out.append(SeriesDrift(s.entity, s.metric, psi(x[s.index < cut], x[s.index >= start])))
    return sorted(out, key=lambda d: -d.psi if np.isfinite(d.psi) else 0.0)


def _cluster_count(times: Sequence[datetime], gap: timedelta) -> int:
    ordered = sorted(times)
    if not ordered:
        return 0
    return 1 + sum(1 for a, b in itertools.pairwise(ordered) if b - a > gap)


def drift_report(engine: AlertEngine, series: Sequence[Series], *, recent_days: int = 7) -> dict[str, Any]:
    """Input and output drift of a fitted model over the last ``recent_days`` of ``series``."""
    if not series:
        raise ValueError("no series to monitor")
    end = series[0].index[-1].to_pydatetime() + timedelta(hours=1)
    since = max(end - timedelta(days=recent_days), engine.calibration_end)
    days = (end - since).total_seconds() / 86400
    drifts = input_drift(series, engine.calibration_end, since)
    levels = [d.level for d in drifts]
    scored = engine.score(series)
    alerts = engine.alerts(scored, since=since)
    gap = timedelta(hours=engine.incident_gap_hours)
    clusters = _cluster_count([a.ts for a in alerts], gap)
    rate = clusters / days if days > 0 else float("nan")
    budget: float | None
    if engine.incidents_per_day is not None:
        budget, basis = engine.incidents_per_day, "incident budget"
    else:
        budget = engine.budget_curve.get(engine.multiplier) if engine.budget_curve else None
        basis = "calibration estimate" if budget is not None else "none"
    ratio = rate / budget if budget else None
    major = levels.count("major")
    share_major = major / len(drifts)
    if share_major > 0.2 or (ratio is not None and ratio > 2):
        recommendation = "recalibrate"
    elif major or (ratio is not None and ratio > 1.25):
        recommendation = "investigate"
    else:
        recommendation = "none"
    return {
        "window": {"since": since.isoformat(), "end": end.isoformat(), "days": round(days, 2)},
        "input": {
            "series": len(drifts),
            "levels": {lvl: levels.count(lvl) for lvl in sorted(set(levels))},
            "top": [
                {"entity": d.entity, "metric": d.metric, "psi": round(d.psi, 3), "level": d.level}
                for d in drifts[:15]
            ],
        },
        "output": {
            "alerts": len(alerts),
            "alert_clusters": clusters,
            "clusters_per_day": round(rate, 3),
            "budget_per_day": budget,
            "budget_basis": basis,
            "ratio_to_budget": None if ratio is None else round(ratio, 2),
        },
        "recommendation": recommendation,
        "note": "advisory only: a human decides whether to fit and promote a new model",
    }
