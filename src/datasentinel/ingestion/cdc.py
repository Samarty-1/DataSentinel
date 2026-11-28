"""Change data capture: Debezium change events → bronze change log → silver current state.

Debezium's PostgreSQL connector reads the source database's write-ahead log and publishes one record
per row change to ``<topic.prefix>.<schema>.<table>``. With the JSON converters and schemas disabled
(see :func:`debezium_postgres_config`), each record's key is the primary key as JSON and its value is
the Debezium envelope::

    {"before": {...} | null, "after": {...} | null, "op": "r" | "c" | "u" | "d",
     "ts_ms": ..., "source": {"lsn": ..., "txId": ..., "ts_ms": ..., ...}}

:class:`CdcIngestion` reads that topic through the event-log port and appends one bronze row per
change, then commits offsets, so a crash can only repeat a batch (at-least-once, ADR-0004). The event
id comes from the change's log sequence number (LSN), operation and key, not the Kafka offset, so a
change Debezium sends again after a restart gets the same id and is counted once.

:func:`current_state` folds the change log into the table as it stands at the source: per key, the
change with the highest (LSN, partition, offset) wins, and a delete removes the key.
:meth:`CdcIngestion.materialize` writes that state to a silver table.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pyarrow as pa
from pyiceberg.exceptions import CommitFailedException

from datasentinel.contracts import LogRecord
from datasentinel.contracts.data_contract import parse_timestamp
from datasentinel.core.clock import Clock
from datasentinel.core.errors import TransientError
from datasentinel.core.ids import stable_id
from datasentinel.core.logging import get_logger
from datasentinel.core.retry import RetryPolicy, retry_transient
from datasentinel.eventlog import OutgoingRecord
from datasentinel.eventlog.base import EventLog, dlq_topic
from datasentinel.lakehouse import Lakehouse

log = get_logger(__name__)

OPERATIONS = {"r": "snapshot", "c": "insert", "u": "update", "d": "delete"}

CDC_SCHEMA = pa.schema(
    [
        pa.field("event_id", pa.string(), nullable=False),
        pa.field("key", pa.string(), nullable=False),
        pa.field("op", pa.string(), nullable=False),
        pa.field("lsn", pa.int64(), nullable=False),
        pa.field("tx_id", pa.int64()),
        pa.field("source_time", pa.timestamp("us", tz="UTC"), nullable=False),
        pa.field("topic", pa.string(), nullable=False),
        pa.field("log_partition", pa.int32(), nullable=False),
        pa.field("log_offset", pa.int64(), nullable=False),
        pa.field("ingest_time", pa.timestamp("us", tz="UTC"), nullable=False),
        pa.field("ingest_date", pa.date32(), nullable=False),
        pa.field("before", pa.string()),
        pa.field("after", pa.string()),
    ]
)


def debezium_postgres_config(
    *,
    topic_prefix: str,
    tables: list[str],
    slot: str,
    database: str = "shop",
    host: str = "postgres",
    port: int = 5432,
    user: str = "datasentinel",
    password: str = "${env:DS_PG_PASSWORD}",  # noqa: S107 - a reference the worker resolves, not a secret
    drop_slot_on_stop: bool = False,
) -> dict[str, str]:
    """Connector config for Kafka Connect's REST API.

    The password defaults to a reference that the Connect worker resolves from its own environment
    (``EnvVarConfigProvider``, set up in deploy/compose), so the secret is never stored in the
    connector config. ``drop_slot_on_stop`` is for tests: a production slot must survive restarts, or
    changes made while the connector is down are lost.
    """
    return {
        "connector.class": "io.debezium.connector.postgresql.PostgresConnector",
        "plugin.name": "pgoutput",
        "database.hostname": host,
        "database.port": str(port),
        "database.user": user,
        "database.password": password,
        "database.dbname": database,
        "topic.prefix": topic_prefix,
        "table.include.list": ",".join(tables),
        "slot.name": slot,
        "publication.name": slot,
        "publication.autocreate.mode": "filtered",
        "slot.drop.on.stop": str(drop_slot_on_stop).lower(),
        "snapshot.mode": "initial",
        "tombstones.on.delete": "false",
        "key.converter": "org.apache.kafka.connect.json.JsonConverter",
        "key.converter.schemas.enable": "false",
        "value.converter": "org.apache.kafka.connect.json.JsonConverter",
        "value.converter.schemas.enable": "false",
        "topic.creation.default.replication.factor": "1",
        "topic.creation.default.partitions": "1",
    }


def debezium_topic(topic_prefix: str, table: str) -> str:
    """Topic Debezium writes ``schema.table`` changes to."""
    return f"{topic_prefix}.{table}"


@dataclass(frozen=True)
class CdcStats:
    polled: int = 0
    written: int = 0
    dead_lettered: int = 0
    tombstones: int = 0
    batches: int = 0
    lag_after: int = 0


def _canonical(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def parse_change(record: LogRecord) -> tuple[dict[str, Any] | None, str | None]:
    """One bronze row from a Debezium record, or ``(None, problem)``. Tombstones give ``(None, None)``."""
    if not record.value:
        return None, None
    try:
        env = json.loads(record.value)
        key = json.loads(record.key) if record.key else None
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, f"undecodable change event: {exc}"
    if not isinstance(env, dict) or env.get("op") not in OPERATIONS:
        return None, "not a Debezium change envelope (missing or unknown op)"
    if not isinstance(key, dict) or not key:
        return None, "change event without a primary key"
    source = env.get("source")
    if not isinstance(source, dict) or not isinstance(source.get("lsn"), int):
        return None, "change event without source.lsn"
    image = env.get("before") if env["op"] == "d" else env.get("after")
    if not isinstance(image, dict):
        return None, f"{OPERATIONS[env['op']]} event without its row image"
    ts_ms = source.get("ts_ms", env.get("ts_ms"))
    if not isinstance(ts_ms, int):
        return None, "change event without a source timestamp"
    key_text = _canonical(key)
    return {
        "event_id": stable_id("cdc", record.topic, source["lsn"], env["op"], key_text),
        "key": key_text,
        "op": env["op"],
        "lsn": source["lsn"],
        "tx_id": source.get("txId"),
        "source_time": datetime.fromtimestamp(ts_ms / 1000, UTC),
        "topic": record.topic,
        "log_partition": record.partition,
        "log_offset": record.offset,
        "before": None if env.get("before") is None else _canonical(env["before"]),
        "after": None if env.get("after") is None else _canonical(env["after"]),
    }, None


def _convert(value: Any, kind: pa.DataType) -> Any:
    if value is None:
        return None
    if pa.types.is_timestamp(kind):
        if isinstance(value, str):
            return parse_timestamp(value)
        return datetime.fromtimestamp(value / 1_000_000, UTC)  # MicroTimestamp
    return value


def current_state(changes: pa.Table, schema: pa.Schema) -> pa.Table:
    """The source table as of the last change: latest change per key wins; deletes remove the key."""
    rows = changes.to_pylist()
    seen: set[str] = set()
    latest: dict[str, dict[str, Any]] = {}
    for row in sorted(rows, key=lambda r: (r["lsn"], r["log_partition"], r["log_offset"])):
        if row["event_id"] in seen:  # the same change delivered twice
            continue
        seen.add(row["event_id"])
        latest[row["key"]] = row
    out = []
    for row in sorted(latest.values(), key=lambda r: r["key"]):
        if row["op"] == "d":
            continue
        after = json.loads(row["after"])
        out.append({f.name: _convert(after.get(f.name), f.type) for f in schema})
    return pa.Table.from_pylist(out, schema=schema)


class CdcIngestion:
    def __init__(
        self,
        event_log: EventLog,
        lakehouse: Lakehouse,
        *,
        topic: str,
        bronze_table: str,
        clock: Clock,
        group: str | None = None,
        batch_size: int = 5_000,
        max_batches: int = 100,
        retry: RetryPolicy | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self.log = event_log
        self.lakehouse = lakehouse
        self.topic = topic
        self.table = bronze_table
        self.group = group or f"cdc:{bronze_table}"
        self.clock = clock
        self.batch_size = batch_size
        self.max_batches = max_batches
        self.retry = retry or RetryPolicy()
        self._sleep = sleep
        lakehouse.ensure_table(bronze_table, CDC_SCHEMA, partition_by="ingest_date")
        event_log.create_topic(dlq_topic(topic), 1)

    def run(self) -> CdcStats:
        polled = written = dead = tombstones = batches = 0
        for _ in range(self.max_batches):
            records = self.log.poll(self.group, self.topic, self.batch_size)
            if not records:
                break
            batches += 1
            polled += len(records)
            now = self.clock.now()
            rows: list[dict[str, Any]] = []
            rejects: list[OutgoingRecord] = []
            for record in records:
                row, problem = parse_change(record)
                if row is not None:
                    rows.append({**row, "ingest_time": now, "ingest_date": now.date()})
                elif problem is None:
                    tombstones += 1
                else:
                    rejects.append(_reject(record, problem, now))
            if rows:
                self._append(pa.Table.from_pylist(rows, schema=CDC_SCHEMA))
                written += len(rows)
            if rejects:
                self.log.produce(dlq_topic(self.topic), rejects)
                dead += len(rejects)
            self.log.commit(self.group, self.topic, _next_offsets(records))
        lag = sum(self.log.lag(self.group, self.topic).values())
        stats = CdcStats(polled, written, dead, tombstones, batches, lag)
        log.info("cdc ingestion", extra={"table": self.table, **stats.__dict__})
        return stats

    def materialize(self, silver_table: str, schema: pa.Schema) -> int:
        """Overwrite ``silver_table`` with the current state; return its row count."""
        state = current_state(self.lakehouse.read(self.table), schema)
        self.lakehouse.ensure_table(silver_table, schema)
        self.lakehouse.overwrite_all(silver_table, state)
        return int(state.num_rows)

    def _append(self, table: pa.Table) -> None:
        def attempt() -> None:
            try:
                self.lakehouse.append(self.table, table)
            except CommitFailedException as exc:  # optimistic-concurrency conflict: safe to retry
                self.lakehouse.refresh(self.table)
                raise TransientError(str(exc)) from exc

        kwargs: dict[str, Any] = {} if self._sleep is None else {"sleep": self._sleep}
        retry_transient(attempt, self.retry, **kwargs)


def _reject(record: LogRecord, problem: str, now: datetime) -> OutgoingRecord:
    headers = {
        "error": problem[:1000],
        "source_topic": record.topic,
        "source_partition": str(record.partition),
        "source_offset": str(record.offset),
        "contract": "debezium-envelope",
    }
    return OutgoingRecord(key=record.key or "", value=record.value, timestamp=now, headers=headers)


def _next_offsets(records: list[LogRecord]) -> dict[int, int]:
    out: dict[int, int] = {}
    for record in records:
        out[record.partition] = max(out.get(record.partition, 0), record.offset + 1)
    return out
