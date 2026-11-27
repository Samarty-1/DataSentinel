from __future__ import annotations

from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from datasentinel.contracts.data_contract import DataContract

CONTRACTS = Path(__file__).resolve().parents[3] / "src" / "datasentinel" / "pipelines" / "contracts"


@pytest.fixture
def orders() -> DataContract:
    return DataContract.load(CONTRACTS / "orders.yaml")


def good_order() -> dict[str, object]:
    return {
        "order_id": "o1",
        "customer_id": "c1",
        "product_id": "p1",
        "quantity": 2,
        "unit_price": 9.5,
        "currency": "SGD",
        "channel": "web",
        "status": "placed",
        "order_ts": "2026-01-05T10:00:00+00:00",
    }


def test_all_shipped_contracts_load() -> None:
    names = {DataContract.load(p).name for p in CONTRACTS.glob("*.yaml")}
    assert names == {"orders", "payments", "inventory", "shipments"}


def test_valid_order_passes(orders: DataContract) -> None:
    assert orders.structural_errors(good_order()) == []
    assert orders.semantic_errors(good_order()) == []


def test_structure_catches_missing_extra_null_and_type(orders: DataContract) -> None:
    payload = good_order()
    del payload["channel"]
    payload["coupon"] = "X"
    payload["customer_id"] = None
    payload["quantity"] = "2"
    errors = orders.structural_errors(payload)
    assert "missing field channel" in errors
    assert "unexpected field coupon" in errors
    assert "customer_id is null" in errors
    assert any(e.startswith("quantity is not int") for e in errors)


def test_naive_timestamp_is_a_structural_error(orders: DataContract) -> None:
    payload = good_order() | {"order_ts": "2026-01-05T10:00:00"}
    assert any("order_ts" in e for e in orders.structural_errors(payload))


def test_semantics_catches_range_and_accepted_values(orders: DataContract) -> None:
    payload = good_order() | {"quantity": 0, "currency": "JPY"}
    errors = orders.semantic_errors(payload)
    assert any("quantity below min" in e for e in errors)
    assert any("currency not in accepted" in e for e in errors)


def test_bool_is_not_an_int(orders: DataContract) -> None:
    assert any("quantity" in e for e in orders.structural_errors(good_order() | {"quantity": True}))


@given(st.dictionaries(st.text(max_size=12), st.one_of(st.none(), st.integers(), st.text(), st.floats())))
def test_validation_never_raises_on_arbitrary_payloads(payload: dict[str, object]) -> None:
    contract = DataContract.load(CONTRACTS / "orders.yaml")
    errors = contract.structural_errors(payload)
    if not errors:
        contract.semantic_errors(payload)


def test_contract_requires_timestamp_event_field() -> None:
    with pytest.raises(ValueError, match="must be a timestamp"):
        DataContract.model_validate(
            {
                "name": "x",
                "version": 1,
                "owner": "o",
                "primary_key": "id",
                "event_time_field": "id",
                "freshness_sla_minutes": 5,
                "fields": {"id": {"type": "string"}},
            }
        )
