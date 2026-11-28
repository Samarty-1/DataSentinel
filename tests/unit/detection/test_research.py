"""Phase 12 research components on small synthetic cases."""

from __future__ import annotations

from datetime import timedelta

import numpy as np
import pandas as pd
import pytest

from datasentinel.contracts import Alert, Severity
from datasentinel.detection import Series
from datasentinel.detection.failure import FailurePredictor, failure_dataset, score_predictions
from datasentinel.incidents import DetectedIncident
from datasentinel.lineage import build_lineage
from datasentinel.lineage.discovery import discover, edge_scores, granger_p, table_edges
from datasentinel.lineage.graph import TaskEdges
from datasentinel.rca.learned import FEATURES, LearnedRanker, candidate_features
from tests.conftest import T0

LINEAGE = build_lineage(
    [
        TaskEdges("ingest_orders", ("topic:orders",), ("bronze.orders_raw",)),
        TaskEdges("silver_orders", ("bronze.orders_raw",), ("silver.orders",)),
        TaskEdges("gold_revenue", ("silver.orders",), ("gold.revenue",)),
    ],
    {},
)


def incident(*items: tuple[str, str, int]) -> DetectedIncident:
    alerts = tuple(
        Alert(
            alert_id=f"{e}{m}{h}",
            entity=e,
            metric=m,
            ts=T0 + timedelta(hours=h),
            value=1.0,
            expected=0.0,
            score=5.0,
            detector="d",
            severity=Severity.WARNING,
            message="",
        )
        for e, m, h in items
    )
    return DetectedIncident("i", alerts)


def test_learned_ranker_learns_which_evidence_points_at_a_task_or_a_topic() -> None:
    source = incident(("bronze.orders_raw", "profile.mean.x", 0), ("silver.orders", "profile.mean.x", 0))
    task = incident(("task:silver_orders", "failed", 0), ("silver.orders", "rows_valid", 0))
    features = candidate_features(task, LINEAGE)
    assert set(features["task:silver_orders"].shape) == {len(FEATURES)}
    examples = [(source, LINEAGE, "topic:orders"), (task, LINEAGE, "task:silver_orders")] * 5
    ranker = LearnedRanker.fit(examples)
    assert ranker.rank(source, LINEAGE)[0].node == "topic:orders"
    assert ranker.rank(task, LINEAGE)[0].node == "task:silver_orders"
    assert set(ranker.coefficients()) == set(FEATURES)
    with pytest.raises(ValueError, match="both"):
        LearnedRanker.fit([])


def test_granger_finds_a_lagged_driver_and_not_noise() -> None:
    rng = np.random.default_rng(0)
    cause = rng.normal(size=600)
    effect = np.roll(cause, 1) * 0.8 + rng.normal(scale=0.3, size=600)
    assert granger_p(cause, effect) < 1e-6
    assert granger_p(rng.normal(size=600), effect) > 1e-3


def test_discovery_scores_against_table_lineage() -> None:
    truth = table_edges(LINEAGE)
    assert truth == {("bronze.orders_raw", "silver.orders"), ("silver.orders", "gold.revenue")}
    rng = np.random.default_rng(1)
    base = np.exp(rng.normal(5, 0.3, 500))
    activity = {
        "bronze.orders_raw": base,
        "silver.orders": base * 0.98,
        "gold.revenue": base * 0.5 + np.exp(rng.normal(3, 0.3, 500)),
    }
    found = discover(activity)
    scores = edge_scores(found["correlation"], truth, sorted(activity), directed=False)
    assert scores["recall"] == 1.0
    assert scores["true_edges"] == 2


def test_failure_predictor_beats_base_rate_when_slowdowns_precede_failures() -> None:
    rng = np.random.default_rng(2)
    index = pd.date_range(T0, periods=24 * 30, freq="h", tz="UTC")
    n = len(index)
    duration = rng.normal(10, 1, n)
    failed = np.zeros(n)
    for start in rng.choice(np.arange(24 * 8, n - 3), 40, replace=False):
        duration[start] = 60  # a slowdown the hour before each failure
        failed[start + 1] = 1
    series = [
        Series("task:t", "failed", index, failed),
        Series("task:t", "attempts", index, 1 + failed),
        Series("task:t", "duration_s", index, duration),
        Series("task:t", "finish_delay_s", index, duration),
    ]
    data = failure_dataset(series, index[24 * 7].to_pydatetime())
    model = FailurePredictor.fit(data)
    scored = score_predictions(data.y, model.predict(data))
    base = score_predictions(data.y, np.full(len(data.y), data.y.mean()))
    assert scored["auc"] > 0.9
    assert scored["brier"] < base["brier"]
