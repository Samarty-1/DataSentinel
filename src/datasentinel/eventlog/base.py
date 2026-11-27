"""Event log port.

Semantics (ADR-0004):

* Records are ordered within a partition; offsets are dense and never reused.
* A consumer group's position is its committed offset. :meth:`EventLog.poll` reads what follows the
  committed position and does not move it, so anything not committed is delivered again: delivery is
  at-least-once.
* One active consumer per group and topic. There is no group rebalancing in this adapter.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from datasentinel.contracts import LogRecord


@dataclass(frozen=True)
class OutgoingRecord:
    key: str
    value: bytes
    timestamp: datetime
    headers: Mapping[str, str] = field(default_factory=dict)


class SeekTo(StrEnum):
    EARLIEST = "earliest"
    LATEST = "latest"


def partition_for(key: str, partitions: int) -> int:
    """Stable partitioner: the same key maps to the same partition in every process."""
    digest = hashlib.sha1(key.encode("utf-8"), usedforsecurity=False).digest()
    return int.from_bytes(digest[:8], "big") % partitions


def dlq_topic(topic: str) -> str:
    return f"{topic}.dlq"


class EventLog(Protocol):
    def create_topic(self, topic: str, partitions: int) -> None: ...

    def partitions(self, topic: str) -> int: ...

    def produce(self, topic: str, records: Sequence[OutgoingRecord]) -> list[tuple[int, int]]:
        """Append records; return ``(partition, offset)`` for each, in input order."""
        ...

    def poll(self, group: str, topic: str, max_records: int) -> list[LogRecord]: ...

    def commit(self, group: str, topic: str, next_offsets: Mapping[int, int]) -> None:
        """Commit, per partition, the offset of the next record the group should read."""
        ...

    def committed(self, group: str, topic: str) -> dict[int, int]: ...

    def end_offsets(self, topic: str) -> dict[int, int]: ...

    def lag(self, group: str, topic: str) -> dict[int, int]: ...

    def seek(self, group: str, topic: str, to: SeekTo | datetime | Mapping[int, int]) -> dict[int, int]:
        """Move a group's committed position; return the previous position (for rollback)."""
        ...

    def apply_retention(self, topic: str, older_than: datetime) -> int: ...
