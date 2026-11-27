from __future__ import annotations

from datetime import date

import pyarrow as pa
import pytest

from datasentinel.lakehouse import Lakehouse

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
