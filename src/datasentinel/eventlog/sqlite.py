"""SQLite implementation of the event log port.

WAL mode gives durable appends and concurrent readers. A single connection guarded by a lock keeps
offset assignment serial per process; writers in other processes are serialised by SQLite's
``BEGIN IMMEDIATE`` lock.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from datasentinel.contracts import LogRecord
from datasentinel.core.clock import ensure_utc
from datasentinel.eventlog.base import OutgoingRecord, SeekTo, partition_for

_SCHEMA = """
CREATE TABLE IF NOT EXISTS topics (
    name TEXT PRIMARY KEY,
    partitions INTEGER NOT NULL CHECK (partitions > 0)
);
CREATE TABLE IF NOT EXISTS heads (
    topic TEXT NOT NULL,
    partition INTEGER NOT NULL,
    next_offset INTEGER NOT NULL,
    PRIMARY KEY (topic, partition)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS records (
    topic TEXT NOT NULL,
    partition INTEGER NOT NULL,
    offset INTEGER NOT NULL,
    key TEXT NOT NULL,
    value BLOB NOT NULL,
    headers TEXT NOT NULL,
    ts_us INTEGER NOT NULL,
    PRIMARY KEY (topic, partition, offset)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS records_ts ON records (topic, partition, ts_us);
CREATE TABLE IF NOT EXISTS group_offsets (
    grp TEXT NOT NULL,
    topic TEXT NOT NULL,
    partition INTEGER NOT NULL,
    next_offset INTEGER NOT NULL,
    PRIMARY KEY (grp, topic, partition)
) WITHOUT ROWID;
"""

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _to_us(moment: datetime) -> int:
    delta = ensure_utc(moment) - _EPOCH
    return (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds


def _from_us(value: int) -> datetime:
    return datetime.fromtimestamp(value / 1_000_000, UTC)


class SqliteEventLog:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA busy_timeout=10000")
        self._conn.executescript(_SCHEMA)
        self._lock = threading.RLock()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextmanager
    def _tx(self) -> Generator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    # topics -----------------------------------------------------------------------------------

    def create_topic(self, topic: str, partitions: int) -> None:
        if partitions < 1:
            raise ValueError("a topic needs at least one partition")
        with self._tx() as conn:
            row = conn.execute("SELECT partitions FROM topics WHERE name = ?", (topic,)).fetchone()
            if row is not None:
                if row[0] != partitions:
                    raise ValueError(f"topic {topic} exists with {row[0]} partitions, not {partitions}")
                return
            conn.execute("INSERT INTO topics (name, partitions) VALUES (?, ?)", (topic, partitions))
            conn.executemany(
                "INSERT INTO heads (topic, partition, next_offset) VALUES (?, ?, 0)",
                [(topic, p) for p in range(partitions)],
            )

    def partitions(self, topic: str) -> int:
        with self._lock:
            row = self._conn.execute("SELECT partitions FROM topics WHERE name = ?", (topic,)).fetchone()
        if row is None:
            raise KeyError(f"unknown topic {topic}")
        return int(row[0])

    def topics(self) -> list[str]:
        with self._lock:
            return [r[0] for r in self._conn.execute("SELECT name FROM topics ORDER BY name")]

    # produce ----------------------------------------------------------------------------------

    def produce(self, topic: str, records: Sequence[OutgoingRecord]) -> list[tuple[int, int]]:
        if not records:
            return []
        count = self.partitions(topic)
        with self._tx() as conn:
            heads = dict(
                conn.execute("SELECT partition, next_offset FROM heads WHERE topic = ?", (topic,)).fetchall()
            )
            coords: list[tuple[int, int]] = []
            rows = []
            for record in records:
                partition = partition_for(record.key, count)
                offset = heads[partition]
                heads[partition] = offset + 1
                coords.append((partition, offset))
                rows.append(
                    (
                        topic,
                        partition,
                        offset,
                        record.key,
                        record.value,
                        json.dumps(dict(record.headers), sort_keys=True),
                        _to_us(record.timestamp),
                    )
                )
            conn.executemany(
                "INSERT INTO records (topic, partition, offset, key, value, headers, ts_us) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            conn.executemany(
                "UPDATE heads SET next_offset = ? WHERE topic = ? AND partition = ?",
                [(nxt, topic, p) for p, nxt in heads.items()],
            )
        return coords

    # consume ----------------------------------------------------------------------------------

    def committed(self, group: str, topic: str) -> dict[int, int]:
        count = self.partitions(topic)
        with self._lock:
            stored = dict(
                self._conn.execute(
                    "SELECT partition, next_offset FROM group_offsets WHERE grp = ? AND topic = ?",
                    (group, topic),
                ).fetchall()
            )
            # A new group starts at the earliest retained record of each partition.
            earliest = self._earliest(topic)
        return {p: int(stored.get(p, earliest[p])) for p in range(count)}

    def _earliest(self, topic: str) -> dict[int, int]:
        rows = self._conn.execute(
            "SELECT h.partition, COALESCE(MIN(r.offset), h.next_offset) "
            "FROM heads h LEFT JOIN records r ON r.topic = h.topic AND r.partition = h.partition "
            "WHERE h.topic = ? GROUP BY h.partition",
            (topic,),
        ).fetchall()
        return {int(p): int(o) for p, o in rows}

    def poll(self, group: str, topic: str, max_records: int) -> list[LogRecord]:
        if max_records < 1:
            raise ValueError("max_records must be positive")
        positions = self.committed(group, topic)
        fetched: list[list[LogRecord]] = []
        with self._lock:
            for partition, start in sorted(positions.items()):
                rows = self._conn.execute(
                    "SELECT offset, key, value, headers, ts_us FROM records "
                    "WHERE topic = ? AND partition = ? AND offset >= ? ORDER BY offset LIMIT ?",
                    (topic, partition, start, max_records),
                ).fetchall()
                fetched.append(
                    [
                        LogRecord(
                            topic=topic,
                            partition=partition,
                            offset=int(offset),
                            key=key,
                            value=bytes(value),
                            headers=json.loads(headers),
                            timestamp=_from_us(int(ts_us)),
                        )
                        for offset, key, value, headers, ts_us in rows
                    ]
                )
        # Round-robin across partitions so one busy partition cannot starve the others,
        # while each partition's records stay in offset order.
        out: list[LogRecord] = []
        depth = 0
        while len(out) < max_records and any(depth < len(batch) for batch in fetched):
            for batch in fetched:
                if depth < len(batch) and len(out) < max_records:
                    out.append(batch[depth])
            depth += 1
        return out

    def commit(self, group: str, topic: str, next_offsets: Mapping[int, int]) -> None:
        heads = self.end_offsets(topic)
        for partition, offset in next_offsets.items():
            if partition not in heads:
                raise ValueError(f"{topic} has no partition {partition}")
            if not 0 <= offset <= heads[partition]:
                raise ValueError(f"offset {offset} outside [0, {heads[partition]}] for {topic}/{partition}")
        with self._tx() as conn:
            conn.executemany(
                "INSERT INTO group_offsets (grp, topic, partition, next_offset) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (grp, topic, partition) DO UPDATE SET next_offset = excluded.next_offset",
                [(group, topic, p, o) for p, o in next_offsets.items()],
            )

    def end_offsets(self, topic: str) -> dict[int, int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT partition, next_offset FROM heads WHERE topic = ? ORDER BY partition", (topic,)
            ).fetchall()
        if not rows:
            raise KeyError(f"unknown topic {topic}")
        return {int(p): int(o) for p, o in rows}

    def lag(self, group: str, topic: str) -> dict[int, int]:
        ends = self.end_offsets(topic)
        return {p: ends[p] - pos for p, pos in self.committed(group, topic).items()}

    def seek(self, group: str, topic: str, to: SeekTo | datetime | Mapping[int, int]) -> dict[int, int]:
        previous = self.committed(group, topic)
        if isinstance(to, SeekTo):
            with self._lock:
                target = self._earliest(topic) if to is SeekTo.EARLIEST else None
            if target is None:
                target = self.end_offsets(topic)
        elif isinstance(to, datetime):
            ts = _to_us(to)
            ends = self.end_offsets(topic)
            target = {}
            with self._lock:
                for partition, end in ends.items():
                    row = self._conn.execute(
                        "SELECT MIN(offset) FROM records WHERE topic = ? AND partition = ? AND ts_us >= ?",
                        (topic, partition, ts),
                    ).fetchone()
                    target[partition] = int(row[0]) if row[0] is not None else end
        else:
            target = {**previous, **dict(to)}
        self.commit(group, topic, target)
        return previous

    # maintenance ------------------------------------------------------------------------------

    def apply_retention(self, topic: str, older_than: datetime) -> int:
        """Delete records older than ``older_than``. Offsets are never reused."""
        with self._tx() as conn:
            cur = conn.execute(
                "DELETE FROM records WHERE topic = ? AND ts_us < ?", (topic, _to_us(older_than))
            )
            return cur.rowcount
