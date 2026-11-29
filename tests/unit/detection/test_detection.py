from __future__ import annotations

from datetime import timedelta

import numpy as np
import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from datasentinel.contracts import Alert, Severity
from datasentinel.detection import DETECTORS, AlertEngine, Series
from datasentinel.detection.detectors import scale_floor, transform_for
from datasentinel.incidents import group_alerts
from datasentinel.lineage import build_lineage
from datasentinel.lineage.graph import TaskEdges
from datasentinel.rca import rank_root_causes
from tests.conftest import T0

INDEX: pd.DatetimeIndex = pd.date_range(T0, periods=24 * 21, freq="h", tz="UTC")


def seasonal(seed: int = 0, n: int = len(INDEX)) -> np.ndarray:
    rng = np.random.default_rng(seed)
    hours = np.arange(n) % 24
    return 100 + 40 * np.sin(2 * np.pi * hours / 24) + rng.normal(0, 3, n)


@settings(max_examples=25, deadline=None)
@given(cut=st.integers(min_value=200, max_value=480), seed=st.integers(0, 1000))
def test_every_detector_is_causal(cut: int, seed: int) -> None:
    """Changing the future must not change any past score."""
    base = seasonal(seed)
    altered = base.copy()
    altered[cut:] = np.random.default_rng(seed + 1).normal(1e4, 1e3, len(base) - cut)
    n_train = min(cut, 300)  # a trained detector learns only from points before the cut
    for name, detector in DETECTORS.items():
        a = detector(base, 1.0, n_train)
        b = detector(altered, 1.0, n_train)
        np.testing.assert_array_equal(a[:cut], b[:cut], err_msg=name)


def test_seasonal_detector_ignores_daily_cycle_but_flags_a_drop() -> None:
    values = seasonal()
    values[400] *= 0.3
    scores = DETECTORS["seasonal_robust_z"].fn(values, 0.5)
    assert np.nanargmax(scores) == 400
    assert np.nanmedian(scores[200:399]) < 2


def test_mlp_forecaster_flags_a_drop_after_calibration() -> None:
    values = seasonal(4)
    values[450] *= 0.3
    scores = DETECTORS["mlp_forecast"](values, 0.5, 24 * 14)
    assert np.isnan(scores[: 24 * 7]).all()  # warm-up: needs a week of same-hour lags
    assert np.nanargmax(scores[24 * 14 :]) + 24 * 14 == 450
    assert np.nanmedian(scores[24 * 14 : 449]) < 3


def test_transform_is_chosen_by_metric_name_not_data() -> None:
    x = np.array([0.0, 10.0, 100.0])
    assert transform_for("rows_valid")(x)[2] == pytest.approx(np.log1p(100))
    assert transform_for("quarantine_rate")(x)[2] == 100.0


def test_scale_floor_never_zero() -> None:
    assert scale_floor(np.zeros(100)) > 0
    assert scale_floor(np.array([])) > 0


def make_series(values: np.ndarray, entity: str = "silver.orders", metric: str = "rows_valid") -> Series:
    return Series(entity, metric, INDEX[: len(values)], values)


def test_engine_calibrates_then_alerts_only_after_calibration() -> None:
    values = seasonal()
    values[24 * 18] *= 0.2  # day 18, after calibration
    values[24 * 10] *= 0.2  # day 10, inside calibration: never alerted
    engine = AlertEngine(("seasonal_robust_z",), calibration_end=INDEX[24 * 14].to_pydatetime())
    scored = engine.score([make_series(values)])
    engine.fit(scored)
    alerts = engine.alerts(scored)
    assert [a.ts for a in alerts] == [INDEX[24 * 18].to_pydatetime()]
    assert alerts[0].expected is not None


def test_incident_budget_raises_thresholds_across_all_series() -> None:
    rng = np.random.default_rng(3)
    many = [make_series(seasonal(seed=i) * rng.uniform(0.8, 1.2), metric=f"m{i}") for i in range(40)]
    cutoff = INDEX[24 * 18].to_pydatetime()
    loose = AlertEngine(("seasonal_robust_z",), calibration_end=cutoff)
    strict = AlertEngine(("seasonal_robust_z",), calibration_end=cutoff, incidents_per_day=0.1)
    scored = loose.score(many)
    loose.fit(scored)
    strict.fit(scored)
    assert loose.multiplier == 1.0
    assert strict.multiplier >= 1.0
    curve = list(strict.budget_curve.values())
    assert curve == sorted(curve, reverse=True)  # a higher multiplier never adds incidents
    assert strict.budget_curve[strict.multiplier] <= 0.1 or strict.multiplier == max(strict.budget_curve)
    assert len(strict.alerts(scored)) <= len(loose.alerts(scored))
    early = AlertEngine(
        ("seasonal_robust_z",), calibration_end=INDEX[24 * 8].to_pydatetime(), incidents_per_day=0.1
    )
    early_scores = early.score(many)
    with pytest.raises(ValueError, match="3 scored calibration days"):
        early.fit(early_scores)


def test_fixed_multiplier_keeps_only_the_stronger_alerts_and_survives_a_save() -> None:
    rng = np.random.default_rng(5)
    many = [make_series(seasonal(seed=i) * rng.uniform(0.8, 1.2), metric=f"m{i}") for i in range(20)]
    cutoff = INDEX[24 * 14].to_pydatetime()
    loose = AlertEngine(("rolling_z",), calibration_end=cutoff)
    strict = AlertEngine(("rolling_z",), calibration_end=cutoff, threshold_multiplier=1.5)
    scored = loose.score(many)
    loose.fit(scored)
    strict.fit(scored)
    assert strict.multiplier == 1.5
    assert strict.budget_curve == {}
    # Same calibration, so the stricter engine keeps exactly the alerts over 1.5x, rescaled.
    expected = {a.alert_id: a.score / 1.5 for a in loose.alerts(scored) if a.score > 1.5}
    got = {a.alert_id: a.score for a in strict.alerts(scored)}
    assert got.keys() == expected.keys()
    assert all(abs(got[k] - expected[k]) < 1e-9 for k in got)
    restored = AlertEngine.from_state(strict.state())
    assert restored.threshold_multiplier == 1.5
    assert [a.alert_id for a in restored.alerts(scored)] == [a.alert_id for a in strict.alerts(scored)]
    # A model saved before the option existed loads with none.
    old = strict.state()
    old.pop("threshold_multiplier")
    assert AlertEngine.from_state(old).threshold_multiplier == 1.0
    with pytest.raises(ValueError, match="not both"):
        AlertEngine(("rolling_z",), calibration_end=cutoff, incidents_per_day=0.5, threshold_multiplier=2.0)
    with pytest.raises(ValueError, match="positive"):
        AlertEngine(("rolling_z",), calibration_end=cutoff, threshold_multiplier=0.0)


def test_engine_requires_fit_and_valid_votes() -> None:
    with pytest.raises(ValueError, match="min_votes"):
        AlertEngine(("robust_z",), calibration_end=T0, min_votes=2)
    engine = AlertEngine(("robust_z",), calibration_end=T0)
    with pytest.raises(RuntimeError, match="fit"):
        engine.alerts([])


LINEAGE = build_lineage(
    [
        TaskEdges("ingest_orders", ("topic:orders",), ("bronze.orders_raw",)),
        TaskEdges("silver_orders", ("bronze.orders_raw",), ("silver.orders",)),
        TaskEdges("ingest_payments", ("topic:payments",), ("bronze.payments_raw",)),
        TaskEdges("silver_payments", ("bronze.payments_raw",), ("silver.payments",)),
        TaskEdges("gold_revenue", ("silver.orders", "silver.payments"), ("gold.revenue",)),
        TaskEdges("ingest_inventory", ("topic:inventory",), ("bronze.inventory_raw",)),
    ],
    {"dashboard:revenue": ("gold.revenue",)},
)


def alert(entity: str, metric: str, hour: int, score: float = 5.0) -> Alert:
    ts = T0 + timedelta(hours=hour)
    return Alert(
        alert_id=f"{entity}{metric}{hour}",
        entity=entity,
        metric=metric,
        ts=ts,
        value=1.0,
        expected=0.0,
        score=score,
        detector="t",
        severity=Severity.WARNING,
        message="",
    )


def test_grouping_splits_by_time_and_lineage() -> None:
    alerts = [
        alert("bronze.orders_raw", "dlq_rate", 1),
        alert("silver.orders", "rows_valid", 2),
        alert("bronze.inventory_raw", "dlq_rate", 2),  # same time, unrelated lineage
        alert("silver.payments", "rows_valid", 30),  # much later
    ]
    incidents = group_alerts(alerts, LINEAGE)
    assert sorted(sorted(i.entities) for i in incidents) == [
        ["bronze.inventory_raw"],
        ["bronze.orders_raw", "silver.orders"],
        ["silver.payments"],
    ]


def test_rca_prefers_source_topic_for_data_shape_alerts() -> None:
    incident = group_alerts(
        [
            alert("bronze.orders_raw", "dlq_rate", 1, 9),
            alert("silver.orders", "rows_valid", 1),
            alert("gold.revenue", "rows_written", 2),
        ],
        LINEAGE,
    )[0]
    assert rank_root_causes(incident, LINEAGE, "evidence")[0].node == "topic:orders"


def test_rca_blames_a_failing_task_over_its_source() -> None:
    incident = group_alerts(
        [alert("task:silver_orders", "failed", 1, 9), alert("gold.revenue", "rows_written", 2)], LINEAGE
    )[0]
    top = rank_root_causes(incident, LINEAGE, "evidence")[0]
    assert top.node == "task:silver_orders"
    assert any("own failures" in e for e in top.evidence)


def test_rca_blames_the_consumer_when_its_topic_lags() -> None:
    # A stuck partition: fewer rows land in bronze while records pile up unread on the topic.
    incident = group_alerts(
        [
            alert("bronze.orders_raw", "consumer_lag", 1, 9),
            alert("bronze.orders_raw", "records_polled", 1),
            alert("silver.orders", "rows_valid", 2),
        ],
        LINEAGE,
    )[0]
    ranked = rank_root_causes(incident, LINEAGE, "evidence")
    assert ranked[0].node == "task:ingest_orders"
    assert any("consumer lag" in e for e in ranked[0].evidence)
    topic = next(h for h in ranked if h.node == "topic:orders")
    assert not any("healthy ingest" in e for e in topic.evidence)


def test_rca_blames_compute_when_many_tasks_slow_down() -> None:
    alerts = [
        alert(f"task:{t}", "duration_s", 1)
        for t in ("ingest_orders", "silver_orders", "silver_payments", "gold_revenue")
    ]
    incident = group_alerts(alerts, LINEAGE)
    merged = max(incident, key=lambda i: len(i.alerts))
    assert rank_root_causes(merged, LINEAGE, "evidence")[0].node == "infra:compute"


def test_earliest_baseline_breaks_simultaneous_alerts_by_score() -> None:
    # A task and its output alert in the same hour: the stronger alert must decide, not set order.
    incident = group_alerts(
        [alert("task:silver_orders", "failed", 1, 2.0), alert("silver.orders", "rows_valid", 1, 9.0)], LINEAGE
    )[0]
    ranking = {h.node: h for h in rank_root_causes(incident, LINEAGE, "earliest")}
    assert ranking["task:silver_orders"].score == pytest.approx(1.0 + 9e-3)
    assert "silver.orders" in ranking["task:silver_orders"].evidence[0]


def test_every_method_returns_a_ranking_with_confidences() -> None:
    incident = group_alerts([alert("silver.orders", "rows_valid", 1)], LINEAGE)[0]
    for method in ("earliest", "coverage", "pagerank", "evidence"):
        ranking = rank_root_causes(incident, LINEAGE, method)
        assert ranking
        assert sum(h.confidence for h in ranking) == pytest.approx(1.0)
