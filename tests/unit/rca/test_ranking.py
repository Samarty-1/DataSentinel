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
