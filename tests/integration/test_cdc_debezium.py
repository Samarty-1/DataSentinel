"""Live change data capture (phase 11): PostgreSQL row changes reach silver through Debezium and Kafka.

Skipped unless the Compose stack is up and these are set (values for deploy/compose):

    DS_TEST_KAFKA=localhost:9092
    DS_TEST_PG=postgresql+psycopg://datasentinel:datasentinel-dev@localhost:55432
    DS_TEST_CONNECT=http://localhost:8083

Pass condition: after a snapshot, inserts, updates (two in one transaction), deletes (one of a row
inserted in the same transaction) and a replay of the whole topic, the silver table equals the source
table row for row.
"""

from __future__ import annotations

import contextlib
import os
import time
import uuid
from collections.abc import Callable
from datetime import UTC
from typing import Any

import httpx
import pyarrow as pa
import pytest
import sqlalchemy as sa

from datasentinel.core.clock import SimulatedClock
from datasentinel.eventlog import SeekTo
from datasentinel.ingestion.cdc import CdcIngestion, debezium_postgres_config
from datasentinel.lakehouse import Lakehouse

KAFKA, PG, CONNECT = (os.environ.get(k) for k in ("DS_TEST_KAFKA", "DS_TEST_PG", "DS_TEST_CONNECT"))
pytestmark = pytest.mark.skipif(
    not (KAFKA and PG and CONNECT),
    reason="needs the Compose stack (DS_TEST_KAFKA, DS_TEST_PG, DS_TEST_CONNECT)",
)
SCHEMA = pa.schema(
    [
        pa.field("customer_id", pa.string()),
        pa.field("segment", pa.string()),
        pa.field("country", pa.string()),
        pa.field("updated_at", pa.timestamp("us", tz="UTC")),
    ]
)
# Each inner list is one transaction. Ten change events in all, counting the 3-row snapshot.
CHANGES = [
    ["INSERT INTO {t} (customer_id, segment, country) VALUES ('c4', 'smb', 'ID')"],
    ["UPDATE {t} SET segment = 'enterprise', updated_at = now() WHERE customer_id = 'c1'"],
    [  # two updates of one row in one transaction
        "UPDATE {t} SET country = 'TH', updated_at = now() WHERE customer_id = 'c2'",
        "UPDATE {t} SET segment = 'smb', updated_at = now() WHERE customer_id = 'c2'",
    ],
    ["DELETE FROM {t} WHERE customer_id = 'c3'"],
    [  # a row that never survives its transaction
        "INSERT INTO {t} (customer_id, segment, country) VALUES ('c5', 'retail', 'VN')",
        "DELETE FROM {t} WHERE customer_id = 'c5'",
    ],
]
EVENTS = 10


def _wait[T](probe: Callable[[], T | None], what: str, timeout: float = 120.0) -> T:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = probe()
        if value:
            return value
        time.sleep(1.0)
    raise TimeoutError(f"timed out waiting for {what}")


def _create_source(engine: sa.Engine, table: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                f"CREATE TABLE {table} (customer_id TEXT PRIMARY KEY, segment TEXT NOT NULL,"
                " country TEXT NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT now())"
            )
        )
        conn.execute(sa.text(f"ALTER TABLE {table} REPLICA IDENTITY FULL"))
        conn.execute(
            sa.text(f"INSERT INTO {table} (customer_id, segment, country) VALUES (:c, :s, :n)"),
            [
                {"c": "c1", "s": "retail", "n": "SG"},
                {"c": "c2", "s": "retail", "n": "MY"},
                {"c": "c3", "s": "smb", "n": "SG"},
            ],
        )


def _apply_changes(engine: sa.Engine, table: str) -> None:
    for transaction in CHANGES:
        with engine.begin() as conn:
            for statement in transaction:
                conn.execute(sa.text(statement.format(t=table)))


def _register(connect: httpx.Client, name: str, config: dict[str, str]) -> None:
    def rest_ready() -> bool:
        try:
            return connect.get("/connectors").status_code == 200
        except httpx.TransportError:  # the worker's REST API starts after the container
            return False

    def running() -> bool:
        status = connect.get(f"/connectors/{name}/status").json()
        tasks = status.get("tasks", [])
        failed = [t for t in tasks if t.get("state") == "FAILED"]
        assert not failed, failed[0].get("trace", "")[:2000]
        return (
            status.get("connector", {}).get("state") == "RUNNING"
            and bool(tasks)
            and all(t.get("state") == "RUNNING" for t in tasks)
        )

    _wait(rest_ready, "the Kafka Connect REST API")
    response = connect.post("/connectors", json={"name": name, "config": config})
    assert response.status_code == 201, response.text
    _wait(running, "the Debezium connector to run")


def _records_at_least(event_log: Any, topic: str, n: int) -> Callable[[], bool]:
    def probe() -> bool:
        try:
            return sum(event_log.end_offsets(topic).values()) >= n
        except KeyError:  # Debezium has not created the topic yet
            return False

    return probe


def _source_rows(engine: sa.Engine, table: str) -> list[tuple[Any, ...]]:
    with engine.connect() as conn:
        rows = conn.execute(
            sa.text(f"SELECT customer_id, segment, country, updated_at FROM {table} ORDER BY customer_id")
        ).all()
    return [(r[0], r[1], r[2], r[3].astimezone(UTC)) for r in rows]


def _silver_rows(lakehouse: Lakehouse) -> list[tuple[Any, ...]]:
    table = lakehouse.read("silver.customers").sort_by("customer_id")
    return [
        (r["customer_id"], r["segment"], r["country"], r["updated_at"].astimezone(UTC))
        for r in table.to_pylist()
    ]


def _drop_slot(engine: sa.Engine, slot: str) -> bool:
    with engine.begin() as conn:
        row = conn.execute(
            sa.text("SELECT active FROM pg_replication_slots WHERE slot_name = :s"), {"s": slot}
        ).first()
        if row is None:
            return True
        if not row[0]:
            conn.execute(sa.text("SELECT pg_drop_replication_slot(:s)"), {"s": slot})
            return True
    return False


def _cleanup(engine: sa.Engine, connect: httpx.Client, name: str, slot: str, table: str) -> None:
    # If the worker never answered, the connector was never registered; keep cleaning up.
    with contextlib.suppress(httpx.TransportError):
        connect.delete(f"/connectors/{name}")
    connect.close()
    _wait(lambda: _drop_slot(engine, slot), "the replication slot to be released", timeout=60.0)
    with engine.begin() as conn:
        conn.execute(sa.text(f"DROP PUBLICATION IF EXISTS {slot}"))
        conn.execute(sa.text(f"DROP TABLE IF EXISTS {table}"))
    engine.dispose()


def test_debezium_changes_reach_silver(lakehouse: Lakehouse, clock: SimulatedClock) -> None:
    from datasentinel.eventlog.kafka import KafkaEventLog  # noqa: PLC0415 - optional dependency

    run = uuid.uuid4().hex[:8]
    table, slot, name, prefix = f"customers_{run}", f"ds_{run}", f"shop-{run}", f"run{run}-"
    topic = f"cdc.public.{table}"  # the event log adds the run prefix, as Debezium's topic.prefix does
    engine = sa.create_engine(f"{PG}/shop")
    _create_source(engine, table)
    event_log = KafkaEventLog(KAFKA or "", prefix=prefix)
    connect = httpx.Client(base_url=CONNECT or "", timeout=30.0)
    try:
        config = debezium_postgres_config(
            topic_prefix=f"{prefix}cdc", tables=[f"public.{table}"], slot=slot, drop_slot_on_stop=True
        )
        _register(connect, name, config)
        _wait(_records_at_least(event_log, topic, 3), "the snapshot")
        _apply_changes(engine, table)
        _wait(_records_at_least(event_log, topic, EVENTS), f"{EVENTS} change events")

        cdc = CdcIngestion(
            event_log, lakehouse, topic=topic, bronze_table="bronze.customers_cdc", clock=clock
        )
        stats = cdc.run()
        assert (stats.written, stats.dead_lettered) == (EVENTS, 0)
        ops = lakehouse.read("bronze.customers_cdc").column("op").to_pylist()
        assert sorted(ops) == sorted(["r", "r", "r", "c", "u", "u", "u", "d", "c", "d"])
        expected = _source_rows(engine, table)
        assert [r[0] for r in expected] == ["c1", "c2", "c4"]
        assert cdc.materialize("silver.customers", SCHEMA) == 3
        assert _silver_rows(lakehouse) == expected

        # Replay the whole topic: bronze doubles, the current state does not change.
        event_log.seek(cdc.group, topic, SeekTo.EARLIEST)
        assert cdc.run().written == EVENTS
        cdc.materialize("silver.customers", SCHEMA)
        assert _silver_rows(lakehouse) == expected
    finally:
        event_log.close()
        _cleanup(engine, connect, name, slot, table)
