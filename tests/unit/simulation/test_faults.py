from __future__ import annotations

import itertools
from datetime import timedelta

from datasentinel.lineage import INFRA_NODE
from datasentinel.simulation.chaos import (
    CategoryShift,
    ChaosEngine,
    Delay,
    Duplicate,
    DuplicateEvents,
    InvalidValues,
    LateArrival,
    NullInjection,
    ResourcePressure,
    SchemaDrift,
    TaskCrash,
    TimestampShift,
    ValueDrift,
    VolumeDrop,
)
from datasentinel.simulation.scenarios import DEFAULT_KINDS, HELD_OUT_KINDS, plan_campaign
from tests.conftest import T0

END = T0 + timedelta(hours=4)


def order(i: int = 1) -> dict[str, object]:
    return {
        "order_id": f"o{i}",
        "customer_id": "c1",
        "product_id": "p1",
        "quantity": 2,
        "unit_price": 10.0,
        "currency": "SGD",
        "channel": "web",
        "status": "placed",
        "order_ts": T0.isoformat(),
    }


def test_field_faults_rewrite_payloads() -> None:
    assert "customerId" in SchemaDrift("f", T0, END).apply(order())  # type: ignore[operator]
    assert NullInjection("f", T0, END).apply(order())["customer_id"] is None  # type: ignore[index]
    assert ValueDrift("f", T0, END, factor=3).apply(order())["unit_price"] == 30.0  # type: ignore[index]
    assert CategoryShift("f", T0, END, value="store").apply(order())["channel"] == "store"  # type: ignore[index]
    assert InvalidValues("f", T0, END, value=0).apply(order())["quantity"] == 0  # type: ignore[index]
    shifted = TimestampShift("f", T0, END, shift_hours=-24).apply(order())
    assert shifted["order_ts"] == (T0 - timedelta(hours=24)).isoformat()  # type: ignore[index]


def test_delivery_faults_return_outcomes() -> None:
    assert VolumeDrop("f", T0, END).apply(order()) is None
    assert DuplicateEvents("f", T0, END, copies=3).apply(order()) == Duplicate(3)
    assert LateArrival("f", T0, END, delay_hours=6).apply(order()) == Delay(timedelta(hours=6))


def test_severity_is_the_affected_share_and_is_deterministic() -> None:
    fault = VolumeDrop("f", T0, END, severity=0.3)
    dropped = [fault.apply(order(i)) is None for i in range(2000)]
    assert 0.25 < sum(dropped) / 2000 < 0.35
    assert dropped == [VolumeDrop("f", T0, END, severity=0.3).apply(order(i)) is None for i in range(2000)]


def test_engine_only_applies_active_faults_on_their_topic() -> None:
    engine = ChaosEngine([VolumeDrop("f", T0, END, topic="orders")], "c")
    assert engine.transform("orders", T0 - timedelta(seconds=1), order()) is not None
    assert engine.transform("orders", T0, order()) is None
    assert engine.transform("payments", T0, order()) is not None
    assert engine.transform("orders", END, order()) is not None


def test_kill_switch_disables_everything() -> None:
    engine = ChaosEngine([VolumeDrop("f", T0, END)], "c")
    engine.stop()
    assert engine.transform("orders", T0, order()) is not None


def test_root_causes() -> None:
    assert VolumeDrop("f", T0, END, topic="payments").root_cause == "topic:payments"
    assert TaskCrash("f", T0, END, task_id="gold_shipment_sla").root_cause == "task:gold_shipment_sla"
    assert ResourcePressure("f", T0, END).root_cause == INFRA_NODE


def test_campaign_covers_every_kind_and_is_reproducible() -> None:
    plan = plan_campaign("c", 3, T0, incidents=len(DEFAULT_KINDS))
    assert {f.kind for f in plan.faults} == set(DEFAULT_KINDS)
    assert not {f.kind for f in plan.faults} & HELD_OUT_KINDS
    again = plan_campaign("c", 3, T0, incidents=len(DEFAULT_KINDS))
    assert [(f.fault_id, f.start, f.end, f.params()) for f in plan.faults] == [
        (f.fault_id, f.start, f.end, f.params()) for f in again.faults
    ]
    windows = sorted((f.start, f.end) for f in plan.faults)
    assert all(a_end <= b_start for (_, a_end), (b_start, _) in itertools.pairwise(windows))
    assert windows[0][0] >= T0 + timedelta(days=14)


def test_combined_incidents_share_a_window_with_different_roots() -> None:
    plan = plan_campaign("h", 9, T0, incidents=20, combined_rate=1.0)
    assert plan.combined_ids
    by_id = {f.fault_id: f for f in plan.faults}
    pairs = list(zip(plan.combined_ids[::2], plan.combined_ids[1::2], strict=True))
    for a, b in pairs:
        assert (by_id[a].start, by_id[a].end) == (by_id[b].start, by_id[b].end)
        assert by_id[a].root_cause != by_id[b].root_cause
