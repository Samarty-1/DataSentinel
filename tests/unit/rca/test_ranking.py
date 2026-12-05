from __future__ import annotations

from datetime import timedelta

import pytest

from datasentinel.contracts import Alert, Severity
from datasentinel.incidents import DetectedIncident
from datasentinel.lineage import build_lineage
from datasentinel.lineage.graph import INFRA_NODE, TaskEdges
from datasentinel.rca import ranking
from tests.conftest import T0

SOURCES = ("orders", "payments", "shipments", "inventory")
LINEAGE = build_lineage(
    [TaskEdges(f"ingest_{s}", (f"topic:{s}",), (f"bronze.{s}_raw",)) for s in SOURCES]
    + [TaskEdges(f"silver_{s}", (f"bronze.{s}_raw",), (f"silver.{s}",)) for s in SOURCES],
    {},
)


def alert(entity: str, metric: str, score: float) -> Alert:
    return Alert(
        alert_id=f"{entity}{metric}",
        entity=entity,
        metric=metric,
        ts=T0 + timedelta(hours=1),
        value=score,
        expected=0.0,
        score=score,
        detector="t",
        severity=Severity.WARNING,
        message="",
    )


def pressure_and_category_shift() -> DetectedIncident:
    # Resource pressure: every task retries and runs long. In the same window the orders source
    # changes a category's share, which shows on its bronze and silver tables.
    stress = [
        alert(f"task:{k}_{s}", m, 5.0)
        for s in SOURCES
        for k in ("ingest", "silver")
        for m in ("attempts", "duration_s")
    ]
    shape = [
        alert(f"{t}.orders{x}", "profile.share.currency=EUR", 2.5)
        for t, x in (("bronze", "_raw"), ("silver", ""))
    ]
    return DetectedIncident("i", tuple(stress + shape))


@pytest.mark.parametrize("explain_away", [False, True])
def test_shared_compute_still_ranks_first(monkeypatch: pytest.MonkeyPatch, explain_away: bool) -> None:
    monkeypatch.setattr(ranking, "EXPLAIN_AWAY_INFRA", explain_away)
    assert ranking.rank_root_causes(pressure_and_category_shift(), LINEAGE)[0].node == INFRA_NODE


def test_a_data_fault_beside_shared_compute_ranks_next(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ranking, "EXPLAIN_AWAY_INFRA", True)
    top3 = [h.node for h in ranking.rank_root_causes(pressure_and_category_shift(), LINEAGE)[:3]]
    assert "topic:orders" in top3
    monkeypatch.setattr(ranking, "EXPLAIN_AWAY_INFRA", False)
    before = [h.node for h in ranking.rank_root_causes(pressure_and_category_shift(), LINEAGE)[:3]]
    assert "topic:orders" not in before


def _top(incident: DetectedIncident) -> str:
    return ranking.rank_root_causes(incident, LINEAGE)[0].node


@pytest.mark.parametrize(
    "metrics",
    [
        ("rows_quarantined", "quarantine_rate"),  # records that broke the contract on arrival
        ("rule.orders_fresh",),  # event times shifted into the past
        ("late_rows", "partitions_touched"),
    ],
)
def test_input_symptoms_on_a_healthy_build_point_at_the_source(
    monkeypatch: pytest.MonkeyPatch, metrics: tuple[str, ...]
) -> None:
    incident = DetectedIncident("i", tuple(alert("silver.orders", m, 4.0) for m in metrics))
    monkeypatch.setattr(ranking, "RELOCATE_INPUT_SYMPTOMS", False)
    assert _top(incident) == "task:silver_orders"
    monkeypatch.setattr(ranking, "RELOCATE_INPUT_SYMPTOMS", True)
    assert _top(incident) == "topic:orders"


def test_a_build_that_changed_values_keeps_the_blame(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ranking, "RELOCATE_INPUT_SYMPTOMS", True)
    # A buggy build scales a column; a stale-data alert on the same table must not move the blame.
    incident = DetectedIncident(
        "i",
        (
            alert("silver.orders", "profile.mean.unit_price", 6.0),
            alert("silver.orders", "rule.orders_fresh", 3.0),
        ),
    )
    assert _top(incident) == "task:silver_orders"


def test_a_crashed_build_keeps_its_catch_up_symptoms(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ranking, "RELOCATE_INPUT_SYMPTOMS", True)
    # The resumed run reads a backlog of old and repeated records: that is the crash's doing.
    incident = DetectedIncident(
        "i",
        (
            alert("task:silver_orders", "failed", 5.0),
            alert("silver.orders", "late_rows", 4.0),
            alert("silver.orders", "duplicates_merged", 4.0),
        ),
    )
    relocated = ranking.relocate_input_symptoms(incident, LINEAGE)
    assert relocated is incident
    assert _top(incident) == "task:silver_orders"


def slowed_ingest_with_waiting_sibling() -> DetectedIncident:
    # ingest_orders runs long. ingest_payments and the silver builds only finish late: they waited
    # behind it in the scheduler queue. The payments side happens to carry slightly more alert weight.
    return DetectedIncident(
        "i",
        (
            alert("task:ingest_orders", "duration_s", 4.0),
            alert("task:ingest_orders", "finish_delay_s", 4.0),
            alert("task:silver_orders", "finish_delay_s", 3.0),
            alert("task:ingest_payments", "finish_delay_s", 4.0),
            alert("task:silver_payments", "finish_delay_s", 4.0),
        ),
    )


def test_a_task_that_only_finished_late_is_not_blamed_for_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ranking, "WAITING_IS_NOT_LATENCY", False)
    assert ranking.rank_root_causes(slowed_ingest_with_waiting_sibling(), LINEAGE)[0].node == (
        "task:ingest_payments"
    )
    monkeypatch.setattr(ranking, "WAITING_IS_NOT_LATENCY", True)
    ranked = ranking.rank_root_causes(slowed_ingest_with_waiting_sibling(), LINEAGE)
    assert ranked[0].node == "task:ingest_orders"
    assert "own latency: ['duration_s', 'finish_delay_s']" in ranked[0].evidence
    waiting = next(h for h in ranked if h.node == "task:ingest_payments")
    assert "only finished late: may have waited for another task" in waiting.evidence


def test_a_task_that_ran_long_keeps_its_latency_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ranking, "WAITING_IS_NOT_LATENCY", True)
    incident = DetectedIncident("i", (alert("task:silver_orders", "duration_s", 4.0),))
    factor, note = ranking._task_evidence(
        "task:silver_orders", LINEAGE, {"task:silver_orders": {"duration_s"}}, {}
    )
    assert factor == 1.5
    assert note == "own latency: ['duration_s']"
    assert ranking.rank_root_causes(incident, LINEAGE)[0].node == "task:silver_orders"


@pytest.mark.parametrize(
    ("entity", "metric", "third"),
    [
        ("silver.payments", "late_rows", "topic:payments"),
        ("task:silver_payments", "duration_s", "task:silver_payments"),
        ("task:silver_payments", "finish_delay_s", "topic:orders"),
    ],
)
def test_third_hypothesis_can_cover_independent_evidence(
    monkeypatch: pytest.MonkeyPatch, entity: str, metric: str, third: str
) -> None:
    incident = DetectedIncident(
        "i",
        (
            alert("task:ingest_orders", "failed", 12.0),
            alert("task:silver_orders", "failed", 12.0),
            alert("silver.orders", "profile.rows", 12.0),
            alert(entity, metric, 2.0),
        ),
    )
    monkeypatch.setattr(ranking, "EXPLAIN_AWAY_FAILED_TASK", False)
    monkeypatch.setattr(ranking, "RESERVE_INDEPENDENT_CAUSE", False)
    baseline = ranking.rank_root_causes(incident, LINEAGE)
    assert [h.node for h in baseline[:3]] == ["task:ingest_orders", "task:silver_orders", "topic:orders"]

    monkeypatch.setattr(ranking, "RESERVE_INDEPENDENT_CAUSE", True)
    ranked = ranking.rank_root_causes(incident, LINEAGE)
    assert ranked[:2] == baseline[:2]
    assert ranked[2].node == third
    assert {h.node for h in ranked} == {h.node for h in baseline}


def crash_beside_payments_drift() -> DetectedIncident:
    # The orders build crashes and retries; in the same window the payments source drifts.
    return DetectedIncident(
        "i",
        (
            alert("task:silver_orders", "failed", 10.0),
            alert("task:silver_orders", "attempts", 8.0),
            alert("silver.orders", "profile.rows", 9.0),
            alert("silver.orders", "profile.null_rate.x", 6.0),
            alert("bronze.orders_raw", "consumer_lag", 3.0),
            alert("bronze.payments_raw", "profile.mean.amount", 3.0),
            alert("silver.payments", "profile.mean.amount", 3.0),
        ),
    )


def test_a_second_fault_beside_a_crashed_task_ranks_next(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ranking, "EXPLAIN_AWAY_FAILED_TASK", False)
    before = [h.node for h in ranking.rank_root_causes(crash_beside_payments_drift(), LINEAGE)]
    assert before[:3] == ["task:silver_orders", "task:ingest_orders", "topic:orders"]

    monkeypatch.setattr(ranking, "EXPLAIN_AWAY_FAILED_TASK", True)
    after = [h.node for h in ranking.rank_root_causes(crash_beside_payments_drift(), LINEAGE)]
    assert after[0] == before[0]
    assert after[1] == "topic:payments"
    assert sorted(after) == sorted(before)


def test_a_source_that_broke_the_build_stays_in_the_top_three(monkeypatch: pytest.MonkeyPatch) -> None:
    # The source's schema change made the build fail: the bronze alert is not explained by the build.
    incident = DetectedIncident(
        "i",
        (
            alert("task:silver_orders", "failed", 10.0),
            alert("silver.orders", "profile.rows", 9.0),
            alert("bronze.orders_raw", "schema.columns", 4.0),
        ),
    )
    monkeypatch.setattr(ranking, "EXPLAIN_AWAY_FAILED_TASK", True)
    top3 = [h.node for h in ranking.rank_root_causes(incident, LINEAGE)[:3]]
    assert top3[0] == "task:silver_orders"
    assert "topic:orders" in top3


def test_only_a_failed_task_is_explained_away(monkeypatch: pytest.MonkeyPatch) -> None:
    # A lead with latency alone is not a failure: the ranking is left as it is.
    incident = DetectedIncident(
        "i",
        (
            alert("task:silver_orders", "duration_s", 10.0),
            alert("silver.orders", "profile.rows", 9.0),
            alert("bronze.payments_raw", "profile.mean.amount", 3.0),
        ),
    )
    ranked = {}
    for on in (False, True):
        monkeypatch.setattr(ranking, "EXPLAIN_AWAY_FAILED_TASK", on)
        ranked[on] = ranking.rank_root_causes(incident, LINEAGE)
    assert ranked[True] == ranked[False]
