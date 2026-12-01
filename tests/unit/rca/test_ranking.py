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
