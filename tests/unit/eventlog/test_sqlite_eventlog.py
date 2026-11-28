from __future__ import annotations

import os
import uuid
from collections import defaultdict
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from datasentinel.eventlog import OutgoingRecord, SeekTo, SqliteEventLog, partition_for

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def rec(key: str, n: int, minutes: int = 0) -> OutgoingRecord:
    return OutgoingRecord(key=key, value=f"{key}:{n}".encode(), timestamp=T0 + timedelta(minutes=minutes))


KAFKA = os.environ.get("DS_KAFKA_BOOTSTRAP")
TOPIC_FIRST = {"create_topic", "partitions", "produce", "end_offsets", "apply_retention"}
GROUP_FIRST = {"poll", "commit", "committed", "lag", "seek"}


class Namespaced:
    """Gives every test its own topics and groups on a shared broker (topics outlive a test)."""

    def __init__(self, inner: Any, prefix: str) -> None:
        self.inner, self.prefix = inner, prefix

    def __getattr__(self, name: str) -> Any:
        method = getattr(self.inner, name)
        if name in TOPIC_FIRST:
            return lambda topic, *a, **k: method(f"{self.prefix}{topic}", *a, **k)
        if name in GROUP_FIRST:
            return lambda group, topic, *a, **k: method(
                f"{self.prefix}{group}", f"{self.prefix}{topic}", *a, **k
            )
        return method


@pytest.fixture(
    params=[
        "sqlite",
        pytest.param(
            "kafka",
            marks=pytest.mark.skipif(not KAFKA, reason="set DS_KAFKA_BOOTSTRAP to test against Kafka"),
        ),
    ]
)
def log(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Any]:
    if request.param == "sqlite":
        event_log: Any = SqliteEventLog(tmp_path / "log.db")
    else:
        from datasentinel.eventlog.kafka import KafkaEventLog  # noqa: PLC0415

        event_log = Namespaced(KafkaEventLog(str(KAFKA)), f"t{uuid.uuid4().hex[:10]}-")
    event_log.create_topic("orders", 4)
    yield event_log
    event_log.close()


def next_offsets(records: list) -> dict[int, int]:  # type: ignore[type-arg]
    out: dict[int, int] = {}
    for r in records:
        out[r.partition] = max(out.get(r.partition, 0), r.offset + 1)
    return out


def test_partitioner_is_stable_and_in_range() -> None:
    assert partition_for("customer-42", 8) == partition_for("customer-42", 8)
    assert {partition_for(f"k{i}", 4) for i in range(200)} == {0, 1, 2, 3}


def test_offsets_are_dense_per_partition(log: Any) -> None:
    coords = log.produce("orders", [rec(f"k{i % 7}", i) for i in range(100)])
    by_partition: dict[int, list[int]] = defaultdict(list)
    for partition, offset in coords:
        by_partition[partition].append(offset)
    for offsets in by_partition.values():
        assert offsets == list(range(len(offsets)))
    assert sum(log.end_offsets("orders").values()) == 100


def test_poll_does_not_advance_without_commit(log: Any) -> None:
    log.produce("orders", [rec("a", i) for i in range(5)])
    first = log.poll("g", "orders", 10)
    assert [r.value for r in log.poll("g", "orders", 10)] == [r.value for r in first]
    log.commit("g", "orders", next_offsets(first))
    assert log.poll("g", "orders", 10) == []
    assert sum(log.lag("g", "orders").values()) == 0


def test_poll_respects_budget_and_does_not_starve_partitions(log: Any) -> None:
    keys = [k for k in (f"k{i}" for i in range(50)) if partition_for(k, 4) in (0, 3)]
    hot = next(k for k in keys if partition_for(k, 4) == 0)
    cold = next(k for k in keys if partition_for(k, 4) == 3)
    log.produce("orders", [rec(hot, i) for i in range(50)] + [rec(cold, 0)])
    batch = log.poll("g", "orders", 10)
    assert len(batch) == 10
    assert any(r.partition == 3 for r in batch)


def test_groups_are_independent(log: Any) -> None:
    log.produce("orders", [rec("a", i) for i in range(3)])
    log.commit("g1", "orders", next_offsets(log.poll("g1", "orders", 10)))
    assert len(log.poll("g2", "orders", 10)) == 3


def test_seek_earliest_latest_and_timestamp(log: Any) -> None:
    log.produce("orders", [rec("a", i, minutes=i) for i in range(10)])
    previous = log.seek("g", "orders", SeekTo.LATEST)
    assert sum(previous.values()) == 0
    assert log.poll("g", "orders", 100) == []
    log.seek("g", "orders", T0 + timedelta(minutes=6))
    assert [r.value for r in log.poll("g", "orders", 100)] == [f"a:{i}".encode() for i in range(6, 10)]
    log.seek("g", "orders", SeekTo.EARLIEST)
    assert len(log.poll("g", "orders", 100)) == 10


def test_retention_never_reuses_offsets(log: Any) -> None:
    log.produce("orders", [rec("a", i, minutes=i) for i in range(10)])
    assert log.apply_retention("orders", T0 + timedelta(minutes=5)) == 5
    remaining = log.poll("new-group", "orders", 100)
    assert [r.offset for r in remaining] == [5, 6, 7, 8, 9]
    (partition, offset), *_ = log.produce("orders", [rec("a", 99, minutes=20)])
    assert offset == 10
    assert partition == remaining[0].partition


def test_commit_rejects_offsets_beyond_head(log: Any) -> None:
    log.produce("orders", [rec("a", 0)])
    partition = partition_for("a", 4)
    with pytest.raises(ValueError, match="outside"):
        log.commit("g", "orders", {partition: 5})


def test_topic_partition_count_is_fixed(log: Any) -> None:
    log.create_topic("orders", 4)
    with pytest.raises(ValueError, match="exists with 4"):
        log.create_topic("orders", 8)


def test_data_survives_reopen(tmp_path: Path) -> None:
    first = SqliteEventLog(tmp_path / "log.db")
    first.create_topic("t", 2)
    first.produce("t", [rec("a", 1)])
    first.commit("g", "t", {partition_for("a", 2): 1})
    first.close()
    second = SqliteEventLog(tmp_path / "log.db")
    assert sum(second.end_offsets("t").values()) == 1
    assert sum(second.lag("g", "t").values()) == 0
    second.close()


# Property: under any interleaving of produce, partial processing and crashes, a consumer that
# commits only what it processed sees every record (no loss), in per-partition order, and only
# re-sees records it had not committed (at-least-once, never skipping).
operations = st.lists(
    st.one_of(
        st.tuples(st.just("produce"), st.lists(st.sampled_from("abcdef"), min_size=1, max_size=8)),
        st.tuples(st.just("consume"), st.integers(min_value=1, max_value=12)),
        st.tuples(st.just("crash"), st.integers(min_value=1, max_value=12)),
    ),
    max_size=40,
)


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(ops=operations)
def test_at_least_once_no_loss_in_order(tmp_path_factory: pytest.TempPathFactory, ops: list) -> None:  # type: ignore[type-arg]
    log = SqliteEventLog(tmp_path_factory.mktemp("prop") / "log.db")
    try:
        _check_at_least_once(log, ops)
    finally:
        log.close()


def _check_at_least_once(log: SqliteEventLog, ops: list) -> None:  # type: ignore[type-arg]
    log.create_topic("t", 3)
    produced: list[bytes] = []
    delivered: list[tuple[int, int, bytes]] = []
    serial = 0
    for op, arg in ops:
        if op == "produce":
            batch = []
            for key in arg:
                batch.append(OutgoingRecord(key=key, value=f"{key}:{serial}".encode(), timestamp=T0))
                produced.append(f"{key}:{serial}".encode())
                serial += 1
            log.produce("t", batch)
        else:
            records = log.poll("g", "t", arg)
            delivered.extend((r.partition, r.offset, r.value) for r in records)
            if op == "consume":
                log.commit("g", "t", next_offsets(records))
            # "crash": processed but never committed, so these must come back
    # Drain.
    while records := log.poll("g", "t", 50):
        delivered.extend((r.partition, r.offset, r.value) for r in records)
        log.commit("g", "t", next_offsets(records))

    assert set(produced) <= {value for _, _, value in delivered}
    first_seen: dict[int, list[int]] = defaultdict(list)
    seen: set[tuple[int, int]] = set()
    for partition, offset, _ in delivered:
        if (partition, offset) not in seen:
            seen.add((partition, offset))
            first_seen[partition].append(offset)
    for offsets in first_seen.values():
        assert offsets == sorted(offsets)
