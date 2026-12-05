from __future__ import annotations

from datetime import timedelta

import numpy as np
import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from datasentinel.contracts import Alert, Severity
from datasentinel.detection import DETECTORS, AlertEngine, Inhibition, Series, default_inhibitions, inhibit
from datasentinel.detection import engine as engine_module
from datasentinel.detection.detectors import scale_floor, step_floor, transform_for
from datasentinel.incidents import DetectedIncident as Incident
from datasentinel.incidents import Grouping, build_incidents, group_alerts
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


def test_step_floor_applies_only_to_stepped_batch_quantiles() -> None:
    stepped = np.where(np.arange(24 * 14) % 10 == 0, -2.0, -1.0)
    smooth = np.random.default_rng(1).normal(20.0, 1.0, 24 * 14)
    assert step_floor("profile.p50.delta", stepped) == pytest.approx(1.0)
    assert step_floor("profile.mean.delta", stepped) == 0.0  # not a quantile
    assert step_floor("profile.p50.unit_price", smooth) == 0.0  # not stepped
    assert step_floor("profile.p50.delta", stepped[:24]) == 0.0  # too short to judge


def test_one_ordinary_step_after_a_quiet_spell_is_not_an_outlier(monkeypatch: pytest.MonkeyPatch) -> None:
    values = np.where(np.arange(24 * 21) % 10 == 0, -2.0, -1.0)
    values[24 * 15 : 24 * 18] = -1.0  # three quiet days after calibration
    values[24 * 18] = -2.0  # one ordinary step
    values[24 * 19] = -40.0  # a real change
    series = make_series(values, entity="bronze.inventory_raw", metric="profile.p50.delta")
    cutoff = INDEX[24 * 14].to_pydatetime()
    monkeypatch.setattr(engine_module, "STEP_FLOOR", False)
    plain = AlertEngine(("rolling_z",), calibration_end=cutoff).score([series])[0].scores["rolling_z"]
    monkeypatch.setattr(engine_module, "STEP_FLOOR", True)
    floored = AlertEngine(("rolling_z",), calibration_end=cutoff).score([series])[0].scores["rolling_z"]
    assert plain[24 * 18] > 10  # without the floor, the step looks like a huge outlier
    assert floored[24 * 18] <= 1.0 + 1e-9
    assert floored[24 * 19] > 5  # a real change still stands out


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


def test_batch_weighting_quiets_small_batch_profiles_and_never_amplifies() -> None:
    rng = np.random.default_rng(3)
    hours = np.arange(len(INDEX)) % 24
    rows = np.where((hours >= 19) & (hours <= 21), 30.0, 150.0)
    # The noise of a batch mean grows as one over the square root of its row count.
    price = 45 + rng.normal(0, 1, len(INDEX)) * 10 / np.sqrt(rows)
    price[24 * 18 + 12] += 15  # a real shift, in a full batch, after calibration
    series = [
        make_series(rows, metric="profile.rows"),
        make_series(price, metric="profile.mean.unit_price"),
        make_series(seasonal(seed=1), metric="rows_valid"),
    ]
    cutoff = INDEX[24 * 14].to_pydatetime()
    plain = AlertEngine(("rolling_z",), calibration_end=cutoff)
    weighted = AlertEngine(("rolling_z",), calibration_end=cutoff, batch_weighting=True)
    before = {s.series.metric: s.scores["rolling_z"] for s in plain.score(series)}
    scored = weighted.score(series)
    after = {s.series.metric: s.scores["rolling_z"] for s in scored}
    assert weighted.batch_refs == {"silver.orders": 150.0}
    small = rows < 150
    profile = "profile.mean.unit_price"
    np.testing.assert_allclose(after[profile][small], before[profile][small] * np.sqrt(30 / 150))
    np.testing.assert_array_equal(after[profile][~small], before[profile][~small])
    # The row count itself and metrics that are not batch statistics are untouched.
    np.testing.assert_array_equal(after["profile.rows"], before["profile.rows"])
    np.testing.assert_array_equal(after["rows_valid"], before["rows_valid"])
    weighted.fit(scored)
    shift = INDEX[24 * 18 + 12].to_pydatetime()
    assert any(a.metric == profile and a.ts == shift for a in weighted.alerts(scored))
    restored = AlertEngine.from_state(weighted.state())
    assert restored.batch_weighting
    assert restored.batch_refs == weighted.batch_refs
    old = weighted.state()
    for key in ("batch_weighting", "batch_refs", "inhibitions"):
        old.pop(key)
    assert not AlertEngine.from_state(old).batch_weighting


def _alert(entity: str, metric: str, hour: int) -> Alert:
    return Alert(
        alert_id=f"{entity}/{metric}/{hour}",
        entity=entity,
        metric=metric,
        ts=T0 + timedelta(hours=hour),
        value=1.0,
        expected=0.0,
        score=5.0,
        detector="rolling_z",
        severity=Severity.CRITICAL,
        message="",
    )


def test_orphan_alerts_that_repeat_a_parent_problem_are_inhibited() -> None:
    rule = Inhibition("silver.payments", "rule.payments_have_orders", "silver.orders", timedelta(days=2))
    parent = _alert("silver.orders", "quarantine_rate", 10)
    within = _alert("silver.payments", "rule.payments_have_orders", 30)
    earlier = _alert("silver.payments", "rule.payments_have_orders", 5)  # before the parent alerted
    later = _alert("silver.payments", "rule.payments_have_orders", 10 + 49)  # past the look-back
    other = _alert("silver.payments", "profile.mean.amount", 30)  # not the referential rule
    alerts = [earlier, parent, within, other, later]
    assert inhibit(alerts, [rule]) == [earlier, parent, other, later]
    assert inhibit(alerts, []) == alerts
    # The packaged rules inhibit each referential rule on its parent and the parent's upstream
    # (raw table, ingest and build tasks), over the rule's own look-back.
    parents = ("silver.orders", "bronze.orders_raw", "task:ingest_orders", "task:silver_orders")
    assert {(i.entity, i.metric, i.source, i.window) for i in default_inhibitions()} == {
        (child, f"rule.{name}", source, timedelta(days=2))
        for child, name in (
            ("silver.payments", "payments_have_orders"),
            ("silver.shipments", "shipments_have_orders"),
        )
        for source in parents
    }
    cutoff = INDEX[24 * 14].to_pydatetime()
    engine = AlertEngine(("rolling_z",), calibration_end=cutoff, inhibitions=[rule])
    engine.fit(engine.score([make_series(seasonal())]))
    assert AlertEngine.from_state(engine.state()).inhibitions == (rule,)


def test_an_alert_upstream_of_the_parent_also_inhibits_orphan_alerts() -> None:
    rules = [
        Inhibition("silver.payments", "rule.payments_have_orders", source, timedelta(days=2))
        for source in ("silver.orders", "bronze.orders_raw")
    ]
    raw = _alert("bronze.orders_raw", "profile.rows", 10)  # the raw table alerted, silver.orders did not
    within = _alert("silver.payments", "rule.payments_have_orders", 30)
    alone = _alert("silver.payments", "rule.payments_have_orders", 100)  # nothing upstream alerted
    assert inhibit([raw, within, alone], rules) == [raw, alone]
    assert inhibit([raw, within, alone], rules[:1]) == [raw, within, alone]


def test_seasonal_window_compares_the_trailing_mean_with_the_same_hours_on_earlier_days() -> None:
    values = seasonal(7)
    values[400:405] *= 0.6  # a five-hour partial drop
    window = DETECTORS["seasonal_window_z"].fn(values, 0.5)
    trailing = pd.Series(values).rolling(3).mean().to_numpy()
    np.testing.assert_array_equal(window, DETECTORS["seasonal_robust_z"].fn(trailing, 0.5))
    assert np.nanargmax(window) in range(402, 407)
    gap = values.copy()
    gap[300] = np.nan
    assert np.isnan(DETECTORS["seasonal_window_z"].fn(gap, 0.5)[300:303]).all()


def test_volume_detectors_score_only_volume_series_and_survive_a_save() -> None:
    series = [
        make_series(seasonal(seed=1), metric="rows_valid"),
        make_series(seasonal(seed=2), metric="profile.mean.unit_price"),
    ]
    cutoff = INDEX[24 * 14].to_pydatetime()
    engine = AlertEngine(
        ("rolling_z",),
        calibration_end=cutoff,
        volume_detectors=("seasonal_robust_z",),
        volume_own_thresholds=True,
    )
    scored = engine.score(series)
    assert {s.series.metric: sorted(s.scores) for s in scored} == {
        "rows_valid": ["rolling_z", "seasonal_robust_z"],
        "profile.mean.unit_price": ["rolling_z"],
    }
    engine.fit(scored)
    volume = engine.calibrations["seasonal_robust_z"]
    key = ("silver.orders", "rows_valid")
    # A series' own threshold, not the larger pooled one, when it has one; pooled as a fallback.
    assert volume.own_first
    assert volume.threshold(key) == volume.per_series[key]
    assert volume.threshold(("silver.orders", "other")) == volume.pooled_threshold
    assert not engine.calibrations["rolling_z"].own_first
    restored = AlertEngine.from_state(engine.state())
    assert restored.volume_detectors == ["seasonal_robust_z"]
    assert restored.volume_own_thresholds
    assert restored.calibrations["seasonal_robust_z"].own_first
    assert [a.alert_id for a in restored.alerts(scored)] == [a.alert_id for a in engine.alerts(scored)]
    old = engine.state()
    for k in ("volume_detectors", "volume_own_thresholds"):
        old.pop(k)
    assert AlertEngine.from_state(old).volume_detectors == []
    with pytest.raises(ValueError, match="unknown"):
        AlertEngine(("rolling_z",), calibration_end=cutoff, volume_detectors=("nope",))


def test_engine_requires_fit_and_valid_votes() -> None:
    with pytest.raises(ValueError, match="min_votes"):
        AlertEngine(("robust_z",), calibration_end=T0, min_votes=2)
    engine = AlertEngine(("robust_z",), calibration_end=T0)
    with pytest.raises(RuntimeError, match="fit"):
        engine.alerts([])


SOURCES = ("a", "b", "c", "d", "e")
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


def test_directed_grouping_splits_faults_that_only_meet_downstream() -> None:
    alerts = [
        alert("bronze.orders_raw", "dlq_rate", 1),
        alert("silver.orders", "rows_valid", 2),
        alert("silver.payments", "rows_valid", 2),  # a second fault, joined to orders only via gold
    ]
    assert len(group_alerts(alerts, LINEAGE)) == 1
    split = group_alerts(alerts, LINEAGE, directed=True)
    expected = [["bronze.orders_raw", "silver.orders"], ["silver.payments"]]
    assert sorted(sorted(i.entities) for i in split) == expected
    # An alert downstream of both still joins them: it may be either fault's symptom.
    joined = group_alerts([*alerts, alert("gold.revenue", "rows", 3)], LINEAGE, directed=True)
    assert len(joined) == 1


def test_bridge_splitting_gives_an_alert_below_both_faults_to_the_stronger_one() -> None:
    alerts = [
        alert("bronze.orders_raw", "dlq_rate", 1, 9),
        alert("silver.orders", "rows_valid", 2, 9),
        alert("silver.payments", "rows_valid", 2, 3),
        alert("gold.revenue", "rows", 3),
    ]
    split = group_alerts(alerts, LINEAGE, directed=True, split_bridges=True)
    expected = [["bronze.orders_raw", "gold.revenue", "silver.orders"], ["silver.payments"]]
    assert sorted(sorted(i.entities) for i in split) == expected


def test_bridge_splitting_leaves_a_single_fault_whole() -> None:
    alerts = [alert("bronze.orders_raw", "dlq_rate", 1), alert("silver.orders", "rows_valid", 2)]
    assert (
        len(
            group_alerts(
                [*alerts, alert("gold.revenue", "rows", 3)], LINEAGE, split_bridges=True, directed=True
            )
        )
        == 1
    )


def test_weak_fragments_fold_back_into_the_strongest_part() -> None:
    real = [alert("bronze.orders_raw", "dlq_rate", 1, 9), alert("silver.orders", "rows_valid", 2, 9)]
    weak = alert("silver.payments", "rows_valid", 2, 1.2)
    folded = group_alerts([*real, weak], LINEAGE, directed=True, fold_weak=True)
    assert [len(i.alerts) for i in folded] == [3]
    strong = alert("silver.payments", "rows_valid", 2, 4.0)
    assert len(group_alerts([*real, strong], LINEAGE, directed=True, fold_weak=True)) == 2


def test_weak_fragments_fold_only_into_a_much_heavier_part() -> None:
    # Two weak parts of similar weight: folding one into the other would let it outrank the real
    # cause there, so with a ratio they stay apart.
    small = [alert("silver.orders", "rows_valid", 1, 1.2), alert("silver.orders", "profile.rows", 1, 1.2)]
    weak = alert("silver.payments", "rows_valid", 1, 1.6)
    assert len(group_alerts([*small, weak], LINEAGE, directed=True, fold_weak=True)) == 1
    assert len(group_alerts([*small, weak], LINEAGE, directed=True, fold_weak=True, fold_ratio=3)) == 2
    real = [alert("bronze.orders_raw", "dlq_rate", 1, 9), alert("silver.orders", "rows_valid", 2, 9)]
    assert len(group_alerts([*real, weak], LINEAGE, directed=True, fold_weak=True, fold_ratio=3)) == 1


def test_corroboration_drops_a_lone_weak_alert_and_keeps_the_rest() -> None:
    lone = alert("bronze.inventory_raw", "dlq_rate", 1, 1.1)
    strong_lone = alert("silver.payments", "rows_valid", 20, 3.0)
    pair = [alert("bronze.orders_raw", "dlq_rate", 40, 1.1), alert("silver.orders", "rows_valid", 40, 1.1)]
    alerts = [lone, strong_lone, *pair]
    kept, incidents = build_incidents(alerts, LINEAGE, Grouping(directed=True, corroborate=1.25))
    assert lone not in kept
    assert len(kept) == 3
    assert sorted(len(i.alerts) for i in incidents) == [1, 2]
    unchanged, _ = build_incidents(alerts, LINEAGE, Grouping(directed=True))
    assert unchanged == alerts


@pytest.mark.parametrize("own_evidence", [False, True])
def test_primary_grouping_suppresses_waits_and_keeps_incidents_with_own_evidence(own_evidence: bool) -> None:
    slow = alert("task:silver_orders", "duration_s", 1).model_copy(update={"value": 120.0, "expected": 10.0})
    finish = alert("task:silver_orders", "finish_delay_s", 1).model_copy(update={"value": 130.0})
    wait = alert("task:silver_payments", "finish_delay_s", 1).model_copy(
        update={"value": 150.0, "expected": 40.0}
    )
    alerts = [slow, finish, wait]
    if own_evidence:
        alerts.append(alert("task:silver_payments", "failed", 1))
    kept, incidents = build_incidents(alerts, LINEAGE)
    assert kept == (alerts if own_evidence else [slow, finish])
    assert len(incidents) == (2 if own_evidence else 1)
    historical, _ = build_incidents(alerts, LINEAGE, suppress_explained_wait_incidents=False)
    assert historical == alerts


@pytest.mark.parametrize(
    ("duration", "finish_at", "hour"), [(120.0, 180.0, 1), (120.0, 130.0, 2), (50.0, 130.0, 1)]
)
def test_queue_wait_suppression_requires_enough_overtime_on_an_earlier_finish_in_the_same_hour(
    duration: float, finish_at: float, hour: int
) -> None:
    slow = alert("task:silver_orders", "duration_s", hour).model_copy(
        update={"value": duration, "expected": 10.0}
    )
    finish = alert("task:silver_orders", "finish_delay_s", hour).model_copy(update={"value": finish_at})
    wait = alert("task:silver_payments", "finish_delay_s", 1).model_copy(
        update={"value": 150.0, "expected": 40.0}
    )
    alerts = [slow, finish, wait]
    kept, incidents = build_incidents(alerts, LINEAGE)
    assert kept == alerts
    assert len(incidents) == 2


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


# Five independent sources, each with an ingest and a silver task, feeding one gold model.
WIDE = build_lineage(
    [
        *(TaskEdges(f"ingest_{s}", (f"topic:{s}",), (f"bronze.{s}_raw",)) for s in SOURCES),
        *(TaskEdges(f"silver_{s}", (f"bronze.{s}_raw",), (f"silver.{s}",)) for s in SOURCES),
        TaskEdges("gold_all", tuple(f"silver.{s}" for s in SOURCES), ("gold.all",)),
    ],
    {},
)


def test_rca_blames_compute_when_unrelated_tasks_slow_down() -> None:
    alerts = [alert(f"task:ingest_{s}", "duration_s", 1) for s in SOURCES[:4]]
    incident = Incident("i", tuple(alerts))
    assert rank_root_causes(incident, WIDE, "evidence")[0].node == "infra:compute"


def test_rca_does_not_blame_compute_for_one_task_failing_and_everything_below_it() -> None:
    # A crash in silver_a makes the gold model fail too; with silver_b also failing, a third of all
    # tasks are stressed, but only two failures have no failing task upstream.
    alerts = [
        alert("task:silver_a", "failed", 1, 9),
        alert("task:silver_b", "failed", 1, 9),
        alert("task:gold_all", "failed", 2),
        alert("task:gold_all", "attempts", 2),
        alert("gold.all", "rows", 3),
    ]
    ranked = rank_root_causes(Incident("i", tuple(alerts)), WIDE, "evidence")
    assert ranked[0].node != "infra:compute"
    assert {h.node for h in ranked[:2]} == {"task:silver_a", "task:silver_b"}


def test_rca_does_not_count_tasks_that_only_finished_late_towards_compute() -> None:
    # One ingest task crashes; its retries hold the scheduler queue, so unrelated tasks finish late.
    alerts = [
        alert("task:ingest_a", "failed", 1, 9),
        alert("task:silver_a", "failed", 1, 9),
        *(alert(f"task:ingest_{s}", "finish_delay_s", 1) for s in SOURCES[1:]),
        alert("silver.a", "rows_valid", 1),
    ]
    assert rank_root_causes(Incident("i", tuple(alerts)), WIDE, "evidence")[0].node == "task:ingest_a"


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


def test_seen_at_this_hour_needs_two_days_at_least_as_extreme_on_the_same_side() -> None:
    values = np.zeros(24 * 15)
    i = 24 * 14 + 18
    values[i] = 9.0
    assert not engine_module.seen_at_this_hour(values, i)  # never this high at 18:00
    values[24 * 3 + 18] = 12.0
    assert not engine_module.seen_at_this_hour(values, i)  # one earlier anomaly cannot hide it
    values[24 * 9 + 18] = 9.0
    assert engine_module.seen_at_this_hour(values, i)  # twice as high at this hour: normal for 18:00
    # The same history does not excuse a value as far the other way, nor one at another hour.
    values[i] = -9.0
    assert not engine_module.seen_at_this_hour(values, i)
    values[i - 1] = 9.0
    assert not engine_module.seen_at_this_hour(values, i - 1)
    values[i] = float("nan")
    assert not engine_module.seen_at_this_hour(values, i)


def test_a_new_daily_pattern_stops_alerting_once_it_has_recurred(monkeypatch: pytest.MonkeyPatch) -> None:
    values = np.random.default_rng(3).normal(10.0, 1.0, 24 * 21)
    for day in range(15, 21):
        values[24 * day + 18] = 30.0  # from day 15, every 18:00 is high (an evening batch, say)
    values[24 * 20 + 9] = 30.0  # and one 09:00 value is high, never seen at 09:00 before
    series = make_series(values, entity="silver.inventory", metric="profile.p50.delta")
    cutoff = INDEX[24 * 14].to_pydatetime()

    def alert_days(gate: bool) -> set[tuple[int, int]]:
        monkeypatch.setattr(engine_module, "SAME_HOUR_GATE", gate)
        engine = AlertEngine(("rolling_z",), calibration_end=cutoff)
        scored = engine.score([series])
        engine.fit(scored)
        return {((a.ts - INDEX[0].to_pydatetime()).days, a.ts.hour) for a in engine.alerts(scored)}

    ungated, gated = alert_days(False), alert_days(True)
    assert {(day, 18) for day in range(15, 21)} <= ungated
    # The first two evenings still alert; from the third, 18:00 has been this high twice before.
    assert {(15, 18), (16, 18)} <= gated
    assert not {(day, 18) for day in range(17, 21)} & gated
    assert (20, 9) in gated


def test_freshness_floor_drops_short_lags_but_keeps_missed_runs_and_future_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert "rule.orders_fresh" in engine_module.FRESHNESS_METRICS
    values = np.random.default_rng(5).normal(1.0, 0.1, 24 * 21)
    values[24 * 15 + 20] = 15.0  # a quiet last quarter hour: newest order 15 minutes old
    values[24 * 17 + 9] = 75.0  # a missed hourly run: 75 minutes
    values[24 * 19 + 4] = -10080.0  # events stamped a week ahead
    cutoff = INDEX[24 * 14].to_pydatetime()

    def alerted(metric: str, floor: bool) -> set[int]:
        monkeypatch.setattr(engine_module, "FRESHNESS_FLOOR", floor)
        engine = AlertEngine(("rolling_z",), calibration_end=cutoff)
        scored = engine.score([make_series(values, metric=metric)])
        engine.fit(scored)
        return {int((a.ts - INDEX[0].to_pydatetime()).total_seconds() // 3600) for a in engine.alerts(scored)}

    short, missed, future = 24 * 15 + 20, 24 * 17 + 9, 24 * 19 + 4
    assert {short, missed, future} <= alerted("rule.orders_fresh", False)
    floored = alerted("rule.orders_fresh", True)
    assert short not in floored
    assert {missed, future} <= floored
    # The floor is for freshness lags only: the same values on another metric still alert.
    assert short in alerted("rule.orders_unique", True)
