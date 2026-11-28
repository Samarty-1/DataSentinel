"""CDC fold and ingestion on the SQLite log, with Debezium-shaped records (live path: test_cdc_debezium)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pyarrow as pa

from datasentinel.core.clock import SimulatedClock
from datasentinel.eventlog import OutgoingRecord, SeekTo, SqliteEventLog
from datasentinel.eventlog.base import dlq_topic
from datasentinel.ingestion.cdc import CdcIngestion, current_state
from datasentinel.lakehouse import Lakehouse
from tests.conftest import T0

TOPIC = "cdc.public.customers"
SCHEMA = pa.schema(
    [
        pa.field("customer_id", pa.string()),
        pa.field("segment", pa.string()),
        pa.field("updated_at", pa.timestamp("us", tz="UTC")),
    ]
)


def change(
    op: str, lsn: int, cid: str, before: dict[str, Any] | None, after: dict[str, Any] | None
) -> OutgoingRecord:
    value = {
        "op": op,
        "before": before,
        "after": after,
        "ts_ms": 1,
        "source": {"lsn": lsn, "txId": 7, "ts_ms": 1000},
    }
    return OutgoingRecord(
        key=json.dumps({"customer_id": cid}), value=json.dumps(value).encode(), timestamp=T0
    )


def row(cid: str, segment: str) -> dict[str, Any]:
    return {"customer_id": cid, "segment": segment, "updated_at": "2026-01-05T01:00:00.000001Z"}


def test_fold_applies_inserts_updates_deletes_and_ignores_replays(
    event_log: SqliteEventLog, lakehouse: Lakehouse, clock: SimulatedClock
) -> None:
    event_log.create_topic(TOPIC, 1)
    changes = [
        change("r", 100, "c1", None, row("c1", "retail")),
        change("r", 100, "c2", None, row("c2", "retail")),
        change("c", 110, "c3", None, row("c3", "smb")),
        change("u", 120, "c1", row("c1", "retail"), row("c1", "enterprise")),
        change("u", 121, "c1", row("c1", "enterprise"), row("c1", "smb")),  # same transaction
        change("d", 130, "c2", row("c2", "retail"), None),
    ]
    event_log.produce(TOPIC, changes)
    event_log.produce(TOPIC, [OutgoingRecord(key="{}", value=b"", timestamp=T0)])  # tombstone
    event_log.produce(TOPIC, [OutgoingRecord(key="k", value=b"not json", timestamp=T0)])
    cdc = CdcIngestion(event_log, lakehouse, topic=TOPIC, bronze_table="bronze.customers_cdc", clock=clock)

    stats = cdc.run()
    assert (stats.written, stats.tombstones, stats.dead_lettered, stats.lag_after) == (6, 1, 1, 0)
    assert len(event_log.poll("inspect", dlq_topic(TOPIC), 10)) == 1
    assert cdc.materialize("silver.customers", SCHEMA) == 2
    state = lakehouse.read("silver.customers").sort_by("customer_id").to_pylist()
    assert [(r["customer_id"], r["segment"]) for r in state] == [("c1", "smb"), ("c3", "smb")]
    assert state[0]["updated_at"] == datetime(2026, 1, 5, 1, 0, 0, 1, tzinfo=UTC)

    # Replay from the start: bronze holds every change twice, the current state is unchanged.
    event_log.seek(cdc.group, TOPIC, SeekTo.EARLIEST)
    assert cdc.run().written == 6
    assert lakehouse.read("bronze.customers_cdc").num_rows == 12
    assert cdc.materialize("silver.customers", SCHEMA) == 2


def test_fold_orders_by_lsn_not_arrival() -> None:
    late_first = [
        {
            "event_id": "b",
            "key": "k",
            "op": "u",
            "lsn": 20,
            "log_partition": 0,
            "log_offset": 0,
            "after": json.dumps(row("k", "new")),
        },
        {
            "event_id": "a",
            "key": "k",
            "op": "c",
            "lsn": 10,
            "log_partition": 0,
            "log_offset": 1,
            "after": json.dumps(row("k", "old")),
        },
    ]
    state = current_state(pa.Table.from_pylist(late_first), SCHEMA)
    assert state.column("segment").to_pylist() == ["new"]
