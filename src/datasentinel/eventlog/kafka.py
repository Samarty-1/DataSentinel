"""Kafka adapter for the event-log port (standard profile, phase 11).

Same semantics as the SQLite adapter (ADR-0004), on a real broker:

* Records go to the partition chosen by :func:`partition_for`, not Kafka's default partitioner, so
  every adapter and process agrees on where a key lives.
* The producer is idempotent with ``acks=all``, so offsets stay dense (no transactions, so no
  control-record gaps).
* :meth:`poll` reads from the group's committed offsets through manually assigned partitions and
  never commits; only :meth:`commit` moves a group. Uncommitted records are therefore redelivered
  (at-least-once). Batches are merged round-robin across partitions, as in the SQLite adapter.
* Retention deletes records with the admin ``delete_records`` call, so offsets are never reused.
  The broker's own time-based retention is off for the platform's topics (``TOPIC_CONFIG``).

Requires ``confluent-kafka`` (extra ``standard``) and a reachable broker.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from confluent_kafka import Consumer, KafkaError, KafkaException, Producer, TopicPartition
from confluent_kafka.admin import AdminClient
from confluent_kafka.cimpl import NewTopic

from datasentinel.contracts import LogRecord
from datasentinel.eventlog.base import OutgoingRecord, SeekTo, partition_for

OFFSET_INVALID = -1001
TIMEOUT_S = 10.0
# Record timestamps are simulated time (ADR-0003), which can sit far from the broker's clock. With
# broker defaults, Kafka deleted records stamped months in the past within one retention check
# (every 5 minutes), and rejects records stamped over an hour in the future. Retention belongs to
# the platform (apply_retention), so its topics turn both off.
TOPIC_CONFIG = {
    "retention.ms": "-1",
    "message.timestamp.after.max.ms": str(2**63 - 1),
}
# Brief gaps while leadership or metadata settle: just after a topic is created (create_topics returns
# when the controller commits, before brokers serve the partitions; 23 of 40 immediate watermark
# queries failed in testing) and after a broker restart. Retried until TIMEOUT_S; others propagate.
TRANSIENT = frozenset(
    {
        KafkaError.NOT_LEADER_FOR_PARTITION,
        KafkaError.LEADER_NOT_AVAILABLE,
        KafkaError.UNKNOWN_TOPIC_OR_PART,
        KafkaError.NOT_COORDINATOR,
        KafkaError.COORDINATOR_LOAD_IN_PROGRESS,
        KafkaError.COORDINATOR_NOT_AVAILABLE,
    }
)


def _retry[T](call: Callable[[], T], timeout: float = TIMEOUT_S) -> T:
    deadline = time.monotonic() + timeout
    while True:
        try:
            return call()
        except KafkaException as exc:
            if exc.args[0].code() not in TRANSIENT or time.monotonic() > deadline:
                raise
        time.sleep(0.1)


def _text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else value.decode()


def _bytes(value: str | bytes | None) -> bytes:
    if value is None:
        return b""
    return value.encode() if isinstance(value, str) else value


def _ms(ts: datetime) -> int:
    return int(ts.timestamp() * 1000)


class KafkaEventLog:
    def __init__(self, bootstrap_servers: str, *, client_id: str = "datasentinel", prefix: str = "") -> None:
        """``prefix`` namespaces every topic and consumer group (tenants, test runs)."""
        self.prefix = prefix
        self.bootstrap = bootstrap_servers
        base: dict[str, str | int | float | bool] = {
            "bootstrap.servers": bootstrap_servers,
            "client.id": client_id,
        }
        self._admin = AdminClient(base)
        self._producer = Producer({**base, "enable.idempotence": True, "acks": "all", "linger.ms": 5})
        self._consumers: dict[str, Consumer] = {}
        self._base = base

    def _t(self, topic: str) -> str:
        return f"{self.prefix}{topic}"

    def close(self) -> None:
        self._producer.flush(TIMEOUT_S)
        for consumer in self._consumers.values():
            consumer.close()
        self._consumers.clear()

    # topics --------------------------------------------------------------------------------

    def create_topic(self, topic: str, partitions: int) -> None:
        futures = self._admin.create_topics(
            [NewTopic(self._t(topic), num_partitions=partitions, replication_factor=1, config=TOPIC_CONFIG)]
        )
        try:
            futures[self._t(topic)].result(TIMEOUT_S)
        except KafkaException as exc:
            if exc.args[0].code() != KafkaError.TOPIC_ALREADY_EXISTS:
                raise
            existing = self.partitions(topic)
            if existing != partitions:
                raise ValueError(f"{topic} exists with {existing} partitions") from exc
        self._await_ready(topic, partitions)

    def _await_ready(self, topic: str, partitions: int) -> None:
        """Return once every partition has a leader that answers offset queries."""
        name = self._t(topic)
        deadline = time.monotonic() + 3 * TIMEOUT_S
        while True:
            meta = self._admin.list_topics(name, timeout=TIMEOUT_S).topics.get(name)
            if (
                meta is not None
                and meta.error is None
                and len(meta.partitions) == partitions
                and all(p.leader >= 0 for p in meta.partitions.values())
            ):
                try:
                    self._watermarks_once(topic, partitions)
                except KafkaException as exc:
                    if exc.args[0].code() not in TRANSIENT:
                        raise
                else:
                    return
            if time.monotonic() > deadline:
                raise TimeoutError(f"topic {topic} not ready after {3 * TIMEOUT_S:.0f} s")
            time.sleep(0.1)

    def partitions(self, topic: str) -> int:
        name = self._t(topic)
        meta = self._admin.list_topics(name, timeout=TIMEOUT_S).topics.get(name)
        if meta is None or meta.error is not None or not meta.partitions:
            raise KeyError(f"unknown topic {topic}")
        return len(meta.partitions)

    # produce ---------------------------------------------------------------------------------

    def produce(self, topic: str, records: Sequence[OutgoingRecord]) -> list[tuple[int, int]]:
        count = self.partitions(topic)
        results: list[tuple[int, int] | None] = [None] * len(records)
        errors: list[str] = []

        def callback(index: int) -> Any:
            def done(err: KafkaError | None, msg: Any) -> None:
                if err is not None:
                    errors.append(str(err))
                else:
                    results[index] = (msg.partition(), msg.offset())

            return done

        for i, record in enumerate(records):
            # Keep per-partition order: the idempotent producer preserves send order per partition.
            self._producer.produce(
                self._t(topic),
                key=record.key.encode(),
                value=record.value,
                partition=partition_for(record.key, count),
                timestamp=_ms(record.timestamp),
                headers=list(record.headers.items()),
                on_delivery=callback(i),
            )
            self._producer.poll(0)
        self._producer.flush(TIMEOUT_S)
        if errors or any(r is None for r in results):
            raise RuntimeError(f"produce to {topic} failed: {errors[:3] or 'not all records delivered'}")
        return [r for r in results if r is not None]

    # consumer groups ---------------------------------------------------------------------------

    def _consumer(self, group: str) -> Consumer:
        consumer = self._consumers.get(group)
        if consumer is None:
            consumer = Consumer(
                {
                    **self._base,
                    "group.id": f"{self.prefix}{group}",
                    "enable.auto.commit": False,
                    "enable.auto.offset.store": False,
                    "auto.offset.reset": "earliest",
                    "isolation.level": "read_uncommitted",
                }
            )
            self._consumers[group] = consumer
        return consumer

    def _watermarks_once(self, topic: str, partitions: int) -> dict[int, tuple[int, int]]:
        consumer = self._consumer("datasentinel-admin")
        return {
            p: consumer.get_watermark_offsets(
                TopicPartition(self._t(topic), p), timeout=TIMEOUT_S, cached=False
            )
            for p in range(partitions)
        }

    def _watermarks(self, topic: str) -> dict[int, tuple[int, int]]:
        count = self.partitions(topic)
        return _retry(lambda: self._watermarks_once(topic, count))

    def end_offsets(self, topic: str) -> dict[int, int]:
        return {p: high for p, (_, high) in self._watermarks(topic).items()}

    def committed(self, group: str, topic: str) -> dict[int, int]:
        marks = self._watermarks(topic)
        consumer = self._consumer(group)
        wanted = [TopicPartition(self._t(topic), p) for p in marks]
        stored = _retry(lambda: consumer.committed(wanted, timeout=TIMEOUT_S))
        out = {}
        for tp in stored:
            low = marks[tp.partition][0]
            # A new group starts at the earliest retained record, like the SQLite adapter.
            out[tp.partition] = low if tp.offset == OFFSET_INVALID else max(tp.offset, low)
        return out

    def lag(self, group: str, topic: str) -> dict[int, int]:
        ends = self.end_offsets(topic)
        return {p: ends[p] - pos for p, pos in self.committed(group, topic).items()}

    def commit(self, group: str, topic: str, next_offsets: Mapping[int, int]) -> None:
        heads = self.end_offsets(topic)
        for partition, offset in next_offsets.items():
            if partition not in heads:
                raise ValueError(f"{topic} has no partition {partition}")
            if not 0 <= offset <= heads[partition]:
                raise ValueError(f"offset {offset} outside [0, {heads[partition]}] for {topic}/{partition}")
        if next_offsets:
            self._consumer(group).commit(
                offsets=[TopicPartition(self._t(topic), p, o) for p, o in next_offsets.items()],
                asynchronous=False,
            )

    def poll(self, group: str, topic: str, max_records: int) -> list[LogRecord]:
        if max_records < 1:
            raise ValueError("max_records must be positive")
        positions = self.committed(group, topic)
        heads = self.end_offsets(topic)
        wanted = {p: min(heads[p], start + max_records) for p, start in positions.items()}
        pending = {p for p, start in positions.items() if wanted[p] > start}
        if not pending:
            return []
        consumer = self._consumer(group)
        consumer.assign([TopicPartition(self._t(topic), p, positions[p]) for p in sorted(pending)])
        fetched: dict[int, list[LogRecord]] = {p: [] for p in pending}
        next_offset = {p: positions[p] for p in pending}
        try:
            while pending:
                # consume() blocks until it has num_messages or the timeout passes, so ask for exactly
                # the records still expected; asking for max_records waited the full timeout per poll.
                remaining = sum(wanted[p] - next_offset[p] for p in pending)
                messages = consumer.consume(num_messages=remaining, timeout=TIMEOUT_S)
                if not messages:
                    raise TimeoutError(f"no records from {topic} {sorted(pending)} before the timeout")
                for msg in messages:
                    if msg.error() is not None:
                        raise KafkaException(msg.error())
                    p, offset = msg.partition(), msg.offset()
                    if p is None or offset is None or p not in pending or offset >= wanted[p]:
                        continue
                    _, ts_ms = msg.timestamp()
                    fetched[p].append(
                        LogRecord(
                            topic=topic,
                            partition=p,
                            offset=offset,
                            key=_text(msg.key()),
                            value=_bytes(msg.value()),
                            headers={str(h[0]): _text(h[1]) for h in (msg.headers() or [])},
                            timestamp=datetime.fromtimestamp(ts_ms / 1000, UTC),
                        )
                    )
                    next_offset[p] = offset + 1
                    if offset + 1 >= wanted[p]:
                        pending.discard(p)
        finally:
            consumer.unassign()
        out: list[LogRecord] = []
        depth = 0
        batches = [fetched[p] for p in sorted(fetched)]
        while len(out) < max_records and any(depth < len(b) for b in batches):
            for batch in batches:
                if depth < len(batch) and len(out) < max_records:
                    out.append(batch[depth])
            depth += 1
        return out

    def seek(self, group: str, topic: str, to: SeekTo | datetime | Mapping[int, int]) -> dict[int, int]:
        previous = self.committed(group, topic)
        marks = self._watermarks(topic)
        if to is SeekTo.EARLIEST:
            target = {p: low for p, (low, _) in marks.items()}
        elif to is SeekTo.LATEST:
            target = {p: high for p, (_, high) in marks.items()}
        elif isinstance(to, datetime):
            found = self._consumer(group).offsets_for_times(
                [TopicPartition(self._t(topic), p, _ms(to)) for p in marks], timeout=TIMEOUT_S
            )
            target = {tp.partition: marks[tp.partition][1] if tp.offset < 0 else tp.offset for tp in found}
        else:
            target = dict(to)
        self.commit(group, topic, target)
        return previous

    def apply_retention(self, topic: str, older_than: datetime) -> int:
        """Delete records with a timestamp before ``older_than``; return how many were deleted."""
        marks = self._watermarks(topic)
        found = self._consumer("datasentinel-admin").offsets_for_times(
            [TopicPartition(self._t(topic), p, _ms(older_than)) for p in marks], timeout=TIMEOUT_S
        )
        cut = {tp.partition: marks[tp.partition][1] if tp.offset < 0 else tp.offset for tp in found}
        doomed = [TopicPartition(self._t(topic), p, o) for p, o in cut.items() if o > marks[p][0]]
        if not doomed:
            return 0
        for future in self._admin.delete_records(doomed).values():
            future.result(TIMEOUT_S)
        return sum(o - marks[p][0] for p, o in cut.items() if o > marks[p][0])
