from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pyarrow as pa
import pytest

from datasentinel.lakehouse import Lakehouse
from datasentinel.lakehouse.catalog import INTERVAL_PROPERTY

SCHEMA = pa.schema(
    [
        pa.field("id", pa.string(), nullable=False),
        pa.field("day", pa.date32(), nullable=False),
        pa.field("v", pa.float64()),
    ]
)
D1, D2, D3 = date(2026, 1, 1), date(2026, 1, 2), date(2026, 1, 3)


def rows(*items: tuple[str, date, float]) -> pa.Table:
    return pa.Table.from_pylist([{"id": i, "day": d, "v": v} for i, d, v in items], schema=SCHEMA)


def ids(lakehouse: Lakehouse, snapshot_id: int | None = None) -> list[str]:
    return sorted(lakehouse.read("silver.t", snapshot_id=snapshot_id).column("id").to_pylist())


def test_replace_partitions_touches_only_named_days(lakehouse: Lakehouse) -> None:
    lakehouse.ensure_table("silver.t", SCHEMA, partition_by="day")
    lakehouse.append("silver.t", rows(("a", D1, 1), ("b", D2, 2), ("c", D3, 3)))
    lakehouse.replace_partitions("silver.t", rows(("a2", D1, 9)), "day", [D1, D2])
    assert ids(lakehouse) == ["a2", "c"]


def test_replace_rejects_rows_outside_partitions(lakehouse: Lakehouse) -> None:
    lakehouse.ensure_table("silver.t", SCHEMA, partition_by="day")
    with pytest.raises(ValueError, match="outside"):
        lakehouse.replace_partitions("silver.t", rows(("x", D3, 1)), "day", [D1])


def test_time_travel_and_rollback(lakehouse: Lakehouse) -> None:
    lakehouse.ensure_table("silver.t", SCHEMA, partition_by="day")
    good = lakehouse.append("silver.t", rows(("a", D1, 1)))
    lakehouse.replace_partitions("silver.t", rows(("bad", D1, -1)), "day", [D1])
    assert ids(lakehouse) == ["bad"]
    assert good is not None
    assert ids(lakehouse, snapshot_id=good) == ["a"]
    before = lakehouse.rollback("silver.t", good)
    assert ids(lakehouse) == ["a"]
    assert before is not None
    assert before != good
    lakehouse.rollback("silver.t", before)  # roll forward again
    assert ids(lakehouse) == ["bad"]


def test_rollback_to_unknown_snapshot_fails(lakehouse: Lakehouse) -> None:
    lakehouse.ensure_table("silver.t", SCHEMA)
    lakehouse.append("silver.t", rows(("a", D1, 1)))
    with pytest.raises(ValueError, match="no snapshot"):
        lakehouse.rollback("silver.t", 12345)


def test_ensure_table_detects_missing_columns(lakehouse: Lakehouse) -> None:
    lakehouse.ensure_table("silver.t", SCHEMA)
    wider = SCHEMA.append(pa.field("extra", pa.string()))
    with pytest.raises(ValueError, match="missing columns"):
        lakehouse.ensure_table("silver.t", wider)


def test_empty_append_creates_no_snapshot(lakehouse: Lakehouse) -> None:
    lakehouse.ensure_table("silver.t", SCHEMA)
    assert lakehouse.append("silver.t", SCHEMA.empty_table()) is None
    assert lakehouse.snapshots("silver.t") == []


def test_snapshot_retention_keeps_newest_and_current(tmp_path: Path) -> None:
    lake = Lakehouse(
        f"sqlite:///{(tmp_path / 'c.db').as_posix()}", tmp_path / "wh", keep_snapshots=3, expire_every=1000
    )
    try:
        lake.ensure_table("silver.t", SCHEMA)
        snapshot_ids = [lake.append("silver.t", rows((f"r{i}", D1, i))) for i in range(6)]
        assert lake.expire_snapshots("silver.t") == 3
        remaining = [s.snapshot_id for s in lake.snapshots("silver.t")]
        assert remaining == snapshot_ids[-3:]
        assert lake.read("silver.t").num_rows == 6  # expiry never changes the current data
    finally:
        lake.close()


def test_retention_keeps_newest_snapshot_of_each_data_day(tmp_path: Path) -> None:
    lake = Lakehouse(
        f"sqlite:///{(tmp_path / 'c.db').as_posix()}", tmp_path / "wh", keep_snapshots=2, expire_every=1000
    )
    try:
        lake.ensure_table("silver.t", SCHEMA)
        ids: dict[tuple[int, int], int | None] = {}
        for day in range(3):
            for hour in range(4):
                stamp = datetime(2026, 1, 1 + day, hour, tzinfo=UTC).isoformat()
                ids[(day, hour)] = lake.replace_partitions(
                    "silver.t",
                    rows((f"r{day}{hour}", D1, hour)),
                    "day",
                    [D1],
                    properties={INTERVAL_PROPERTY: stamp},
                )
        lake.expire_snapshots("silver.t")
        remaining = {s.snapshot_id for s in lake.snapshots("silver.t")}
        # An overwrite commits a delete and an append snapshot, so the newest two are the last commit.
        # The last commit of every earlier day survives as a rollback point; nothing else does.
        assert {ids[(0, 3)], ids[(1, 3)], ids[(2, 3)]} <= remaining
        assert len(remaining) == 4
        assert ids[(1, 2)] not in remaining
        # A writer that does not stamp (wall-clock commit time, months after the data) must not
        # make every stamped day look old: regression for the tune2/heldout2 campaigns.
        lake.replace_partitions("silver.t", rows(("u", D1, 0)), "day", [D1])
        lake.expire_snapshots("silver.t")
        assert {ids[(0, 3)], ids[(1, 3)], ids[(2, 3)]} <= {s.snapshot_id for s in lake.snapshots("silver.t")}
        lake.expire_snapshots("silver.t", keep_daily_days=2)
        assert ids[(0, 3)] not in {s.snapshot_id for s in lake.snapshots("silver.t")}
    finally:
        lake.close()


def test_retention_runs_automatically(tmp_path: Path) -> None:
    lake = Lakehouse(
        f"sqlite:///{(tmp_path / 'c.db').as_posix()}", tmp_path / "wh", keep_snapshots=2, expire_every=4
    )
    try:
        lake.ensure_table("silver.t", SCHEMA)
        for i in range(8):
            lake.append("silver.t", rows((f"r{i}", D1, i)))
        assert len(lake.snapshots("silver.t")) <= 2 + 3  # expired at commits 4 and 8
    finally:
        lake.close()


def test_handle_cache_sees_other_writers_after_refresh(tmp_path: Path) -> None:
    uri = f"sqlite:///{(tmp_path / 'c.db').as_posix()}"
    first, second = Lakehouse(uri, tmp_path / "wh"), Lakehouse(uri, tmp_path / "wh")
    try:
        first.ensure_table("silver.t", SCHEMA)
        first.append("silver.t", rows(("a", D1, 1)))
        assert second.read("silver.t").num_rows == 1
        first.append("silver.t", rows(("b", D1, 2)))
        assert second.refresh("silver.t") is not None
        assert second.read("silver.t").num_rows == 2
    finally:
        first.close()
        second.close()


def test_compaction_merges_files_without_changing_rows(lakehouse: Lakehouse) -> None:
    lakehouse.ensure_table("silver.t", SCHEMA, partition_by="day")
    for i in range(5):
        lakehouse.append("silver.t", rows((f"r{i}", D1, i), (f"s{i}", D2, i)))
    before = lakehouse.read("silver.t").sort_by("id")
    assert lakehouse.compact_partition("silver.t", "day", D1) == 5
    assert lakehouse.compact_partition("silver.t", "day", D1) == 0
    assert lakehouse.read("silver.t").sort_by("id").equals(before)
