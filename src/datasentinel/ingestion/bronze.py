"""Event log → bronze.

Loop per batch: poll → structural validation → append valid rows to bronze → route invalid rows to
the DLQ → commit offsets. The bronze write happens before the commit, so a crash can only repeat a
batch (at-least-once, ADR-0004); silver deduplicates on ``event_id``.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import pyarrow as pa
from pyiceberg.exceptions import CommitFailedException

from datasentinel.contracts import LogRecord
from datasentinel.contracts.data_contract import DataContract, parse_timestamp
from datasentinel.core.clock import Clock
from datasentinel.core.errors import TransientError
from datasentinel.core.ids import stable_id
from datasentinel.core.logging import get_logger
from datasentinel.core.retry import RetryPolicy, retry_transient
from datasentinel.eventlog import OutgoingRecord
from datasentinel.eventlog.base import EventLog, dlq_topic
from datasentinel.lakehouse import Lakehouse

log = get_logger(__name__)

BRONZE_SCHEMA = pa.schema(
    [
        pa.field("event_id", pa.string(), nullable=False),
        pa.field("source", pa.string(), nullable=False),
        pa.field("key", pa.string(), nullable=False),
        pa.field("topic", pa.string(), nullable=False),
        pa.field("log_partition", pa.int32(), nullable=False),
        pa.field("log_offset", pa.int64(), nullable=False),
        pa.field("event_time", pa.timestamp("us", tz="UTC"), nullable=False),
        pa.field("ingest_time", pa.timestamp("us", tz="UTC"), nullable=False),
        pa.field("ingest_date", pa.date32(), nullable=False),
        pa.field("batch_id", pa.string(), nullable=False),
        pa.field("payload", pa.string(), nullable=False),
    ]
)

ENVELOPE_FIELDS = ("event_id", "source", "event_time", "payload")


def envelope(event_id: str, source: str, event_time: datetime, payload: dict[str, Any]) -> bytes:
    """Encode a record the way producers put it on the log."""
    return json.dumps(
        {"event_id": event_id, "source": source, "event_time": event_time.isoformat(), "payload": payload},
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


@dataclass(frozen=True)
class IngestionStats:
    polled: int = 0
    written: int = 0
    dead_lettered: int = 0
    batches: int = 0
    lag_after: int = 0


class BronzeIngestion:
    def __init__(
        self,
        event_log: EventLog,
        lakehouse: Lakehouse,
        contract: DataContract,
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
        self.contract = contract
        self.topic = topic
        self.table = bronze_table
        self.group = group or f"bronze:{bronze_table}"
        self.clock = clock
        self.batch_size = batch_size
        self.max_batches = max_batches
        self.retry = retry or RetryPolicy()
        self._sleep = sleep
        # Partitions the consumer has paused (as a Kafka consumer can): polled but not processed or
        # committed, so their records wait as lag.
        self.paused: set[int] = set()
        lakehouse.ensure_table(bronze_table, BRONZE_SCHEMA, partition_by="ingest_date")
        event_log.create_topic(dlq_topic(topic), 1)

    def run(self) -> IngestionStats:
        polled = written = dead = batches = 0
        for _ in range(self.max_batches):
            records = [
                r
                for r in self.log.poll(self.group, self.topic, self.batch_size)
                if r.partition not in self.paused
            ]
            if not records:
                break
            batches += 1
            polled += len(records)
            now = self.clock.now()
            batch_id = stable_id(self.group, records[0].partition, records[0].offset, len(records))
            rows, rejects = self._split(records, now, batch_id)
            if rows:
                table = pa.Table.from_pylist(rows, schema=BRONZE_SCHEMA)
                self._append(table)
                written += len(rows)
            if rejects:
                self.log.produce(dlq_topic(self.topic), rejects)
                dead += len(rejects)
            self.log.commit(self.group, self.topic, _next_offsets(records))
        lag = sum(self.log.lag(self.group, self.topic).values())
        stats = IngestionStats(polled, written, dead, batches, lag)
        log.info("bronze ingestion", extra={"table": self.table, **stats.__dict__})
        return stats

    def _append(self, table: pa.Table) -> None:
        def attempt() -> None:
            try:
                self.lakehouse.append(self.table, table)
            except CommitFailedException as exc:  # optimistic-concurrency conflict: safe to retry
                self.lakehouse.refresh(self.table)
                raise TransientError(str(exc)) from exc

        kwargs: dict[str, Any] = {} if self._sleep is None else {"sleep": self._sleep}
        retry_transient(attempt, self.retry, **kwargs)

    def _split(
        self, records: list[LogRecord], now: datetime, batch_id: str
    ) -> tuple[list[dict[str, Any]], list[OutgoingRecord]]:
        rows: list[dict[str, Any]] = []
        rejects: list[OutgoingRecord] = []
        for record in records:
            errors, env, event_time = self._validate(record)
            if errors or env is None or event_time is None:
                rejects.append(
                    OutgoingRecord(
                        key=record.key,
                        value=record.value,
                        timestamp=now,
                        headers={
                            "error": "; ".join(errors)[:1000],
                            "source_topic": record.topic,
                            "source_partition": str(record.partition),
                            "source_offset": str(record.offset),
                            "contract": f"{self.contract.name}@v{self.contract.version}",
                        },
                    )
                )
                continue
            rows.append(
                {
                    "event_id": env["event_id"],
                    "source": env["source"],
                    "key": record.key,
                    "topic": record.topic,
                    "log_partition": record.partition,
                    "log_offset": record.offset,
                    "event_time": event_time,
                    "ingest_time": now,
                    "ingest_date": now.date(),
                    "batch_id": batch_id,
                    "payload": json.dumps(env["payload"], separators=(",", ":"), sort_keys=True),
                }
            )
        return rows, rejects

    def _validate(self, record: LogRecord) -> tuple[list[str], dict[str, Any] | None, datetime | None]:
        try:
            env = json.loads(record.value)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return [f"undecodable record: {exc}"], None, None
        problem = _envelope_problem(env)
        if problem is not None:
            return [problem], None, None
        event_time = parse_timestamp(env["event_time"])
        return self.contract.structural_errors(env["payload"]), env, event_time


def _envelope_problem(env: Any) -> str | None:
    if not isinstance(env, dict):
        return "envelope is not an object"
    missing = [f for f in ENVELOPE_FIELDS if f not in env]
    if missing:
        return f"envelope missing {missing}"
    if not isinstance(env["event_id"], str) or not env["event_id"]:
        return "event_id must be a non-empty string"
    if not isinstance(env["event_time"], str) or parse_timestamp(env["event_time"]) is None:
        return "event_time is not an ISO timestamp with offset"
    if not isinstance(env["payload"], dict):
        return "payload is not an object"
    return None


def _next_offsets(records: list[LogRecord]) -> dict[int, int]:
    out: dict[int, int] = {}
    for record in records:
        out[record.partition] = max(out.get(record.partition, 0), record.offset + 1)
    return out
