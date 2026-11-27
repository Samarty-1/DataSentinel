from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from datasentinel.contracts.data_contract import DataContract
from datasentinel.core.clock import SimulatedClock
from datasentinel.eventlog import OutgoingRecord, SqliteEventLog
from datasentinel.ingestion import BronzeIngestion, envelope
from datasentinel.lakehouse import Lakehouse
from tests.conftest import T0

CONTRACT = DataContract.load(
    Path(__file__).resolve().parents[3] / "src" / "datasentinel" / "pipelines" / "contracts" / "payments.yaml"
)


def payment(i: int, **overrides: object) -> dict[str, object]:
    return {
        "payment_id": f"pay{i}",
        "order_id": f"o{i}",
        "amount": 10.0 + i,
        "currency": "SGD",
        "method": "card",
        "status": "captured",
        "payment_ts": (T0 + timedelta(minutes=i)).isoformat(),
    } | overrides


def put(log: SqliteEventLog, payloads: list[dict[str, object]]) -> None:
    log.produce(
        "payments",
        [
            OutgoingRecord(
                key=str(p["payment_id"]),
                value=envelope(f"ev{n}", "payments-api", T0 + timedelta(minutes=n), p),
                timestamp=T0,
            )
            for n, p in enumerate(payloads)
        ],
    )


@pytest.fixture
def job(event_log: SqliteEventLog, lakehouse: Lakehouse, clock: SimulatedClock) -> BronzeIngestion:
    event_log.create_topic("payments", 2)
    return BronzeIngestion(
        event_log,
        lakehouse,
        CONTRACT,
        topic="payments",
        bronze_table="bronze.payments_raw",
        clock=clock,
        batch_size=7,
    )


def test_valid_records_reach_bronze_and_offsets_commit(
    job: BronzeIngestion, event_log: SqliteEventLog, lakehouse: Lakehouse
) -> None:
    put(event_log, [payment(i) for i in range(20)])
    stats = job.run()
    assert (stats.polled, stats.written, stats.dead_lettered, stats.lag_after) == (20, 20, 0, 0)
    assert stats.batches >= 3  # batch_size 7
    bronze = lakehouse.read("bronze.payments_raw")
    assert bronze.num_rows == 20
    assert json.loads(bronze.column("payload")[0].as_py())["currency"] == "SGD"
    assert job.run().polled == 0  # nothing left


def test_structurally_invalid_records_go_to_dlq_with_reason(
    job: BronzeIngestion, event_log: SqliteEventLog, lakehouse: Lakehouse
) -> None:
    bad_type = payment(1, amount="ten")
    missing = payment(2)
    del missing["method"]
    put(event_log, [payment(0), bad_type, missing])
    event_log.produce("payments", [OutgoingRecord(key="x", value=b"{not json", timestamp=T0)])
    stats = job.run()
    assert (stats.written, stats.dead_lettered) == (1, 3)
    dlq = event_log.poll("inspect", "payments.dlq", 10)
    reasons = sorted(r.headers["error"] for r in dlq)
    assert any("amount is not float" in r for r in reasons)
    assert any("missing field method" in r for r in reasons)
    assert any("undecodable" in r for r in reasons)
    assert all(r.headers["contract"] == "payments@v1" for r in dlq)


def test_semantic_problems_are_not_rejected_at_bronze(
    job: BronzeIngestion, event_log: SqliteEventLog
) -> None:
    put(event_log, [payment(0, currency="JPY", amount=-5.0)])
    assert job.run().written == 1  # bronze keeps what arrived; silver quarantines it


def test_crash_before_commit_redelivers_into_bronze(
    job: BronzeIngestion, event_log: SqliteEventLog, lakehouse: Lakehouse, monkeypatch: pytest.MonkeyPatch
) -> None:
    put(event_log, [payment(i) for i in range(5)])

    def crash(*args: object, **kwargs: object) -> None:
        raise RuntimeError("process died before commit")

    monkeypatch.setattr(event_log, "commit", crash)
    with pytest.raises(RuntimeError):
        job.run()
    monkeypatch.undo()
    job.run()
    bronze = lakehouse.read("bronze.payments_raw")
    assert bronze.num_rows > 5  # duplicates are expected in bronze (ADR-0004)
    assert len(set(bronze.column("event_id").to_pylist())) == 5
