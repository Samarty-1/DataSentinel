"""Multivariate ML detector: one Isolation Forest per entity over all of its metrics.

Trained only on the calibration window. The threshold is the score quantile matching the same
false-alert budget as the univariate detectors, taken from out-of-sample calibration scores: the
calibration window is split in two, a forest fit on the first half scores the second, so the
threshold is not set on the same points the model was trained on. Each alert names the metric whose
standardised value deviates most at that hour, which is what RCA and humans need.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime

import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest

from datasentinel.contracts import Alert, Severity
from datasentinel.core.clock import ensure_utc
from datasentinel.core.ids import stable_id
from datasentinel.detection.detectors import scale_floor, transform_for
from datasentinel.detection.engine import Series


def isolation_forest_alerts(
    series: Sequence[Series],
    *,
    calibration_end: datetime,
    false_alerts_per_entity_day: float = 0.05,
    seed: int = 0,
) -> list[Alert]:
    cutoff = pd.Timestamp(ensure_utc(calibration_end))
    by_entity: dict[str, list[Series]] = defaultdict(list)
    for s in series:
        by_entity[s.entity].append(s)
    out: list[Alert] = []
    target = false_alerts_per_entity_day / 24.0
    for entity, members in sorted(by_entity.items()):
        index = members[0].index
        calib_mask = np.asarray(index < cutoff)
        columns, names = [], []
        for s in members:
            x = transform_for(s.metric)(s.values)
            calib = x[calib_mask]
            finite = calib[np.isfinite(calib)]
            if len(finite) < 48:
                continue
            centre = float(np.median(finite))
            spread = max(float(np.std(finite)), scale_floor(calib))
            columns.append(np.nan_to_num((x - centre) / spread, nan=0.0))
            names.append(s.metric)
        if not columns:
            continue
        features = np.column_stack(columns)
        train = features[calib_mask]
        half = len(train) // 2
        if half < 48:
            continue
        probe = IsolationForest(n_estimators=200, random_state=seed).fit(train[:half])
        held = -probe.score_samples(train[half:])
        threshold = float(np.quantile(held, 1 - target))
        model = IsolationForest(n_estimators=200, random_state=seed).fit(train)
        scores = -model.score_samples(features)
        for i in np.flatnonzero((scores > threshold) & ~calib_mask):
            ts = index[i].to_pydatetime()
            j = int(np.argmax(np.abs(features[i])))
            out.append(
                Alert(
                    alert_id=stable_id(entity, names[j], ts.isoformat(), "isolation_forest"),
                    entity=entity,
                    metric=names[j],
                    ts=ts,
                    value=float(features[i, j]),
                    expected=0.0,
                    score=float(scores[i] / threshold),
                    detector="isolation_forest",
                    severity=Severity.WARNING,
                    message=f"isolation forest on {entity}; largest deviation "
                    f"{names[j]} ({features[i, j]:+.1f} sd)",
                )
            )
    out.sort(key=lambda a: (a.ts, -a.score))
    return out
