"""Thin, typed wrapper over a pyiceberg catalog.

Every write is an Iceberg snapshot, so every change can be inspected (time travel) and undone
(``rollback``). The development profile uses pyiceberg's SQL catalog on SQLite with a local warehouse;
on Windows the warehouse must be a plain drive path, not a ``file://`` URI (ADR-0001).
"""

from __future__ import annotations

import contextlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pyarrow as pa
from pyiceberg.catalog.sql import SqlCatalog
from pyiceberg.exceptions import NamespaceAlreadyExistsError, NoSuchTableError
from pyiceberg.expressions import AlwaysTrue, BooleanExpression
from pyiceberg.table import Table

from datasentinel.lakehouse.expressions import col_in

NAMESPACES = ("bronze", "silver", "gold", "ops")


@dataclass(frozen=True)
class SnapshotInfo:
    snapshot_id: int
    parent_id: int | None
    committed_at: datetime
    operation: str
    summary: dict[str, str]


class Lakehouse:
    def __init__(self, catalog_uri: str, warehouse: Path, name: str = "datasentinel") -> None:
        warehouse.mkdir(parents=True, exist_ok=True)
        self.catalog = SqlCatalog(name, uri=catalog_uri, warehouse=str(warehouse))
        for namespace in NAMESPACES:
            with contextlib.suppress(NamespaceAlreadyExistsError):
                self.catalog.create_namespace(namespace)

    def close(self) -> None:
        self.catalog.engine.dispose()

    # tables ----------------------------------------------------------------------------------

    def exists(self, identifier: str) -> bool:
        return bool(self.catalog.table_exists(identifier))

    def table(self, identifier: str) -> Table:
        return self.catalog.load_table(identifier)

    def ensure_table(self, identifier: str, schema: pa.Schema, partition_by: str | None = None) -> Table:
        """Create the table if missing; otherwise check it still has every expected column."""
        try:
            table = self.catalog.load_table(identifier)
        except NoSuchTableError:
            table = self.catalog.create_table(identifier, schema=schema)
            if partition_by is not None:
                with table.update_spec() as spec:
                    spec.add_identity(partition_by)
                table = self.catalog.load_table(identifier)
            return table
        existing = {field.name for field in table.schema().fields}
        missing = [name for name in schema.names if name not in existing]
        if missing:
            raise ValueError(f"{identifier} is missing columns {missing}")
        return table

    def arrow_schema(self, identifier: str) -> pa.Schema:
        return self.table(identifier).schema().as_arrow()

    def _conform(self, table: Table, data: pa.Table) -> pa.Table:
        target = table.schema().as_arrow()
        return data.select(target.names).cast(target)

    # writes ----------------------------------------------------------------------------------

    def append(self, identifier: str, data: pa.Table) -> int | None:
        table = self.table(identifier)
        if data.num_rows == 0:
            return self.current_snapshot_id(identifier)
        table.append(self._conform(table, data))
        return self.current_snapshot_id(identifier)

    def replace_partitions(
        self, identifier: str, data: pa.Table, column: str, values: Sequence[date]
    ) -> int | None:
        """Atomically replace every row whose ``column`` is in ``values`` with ``data``.

        Rows in ``data`` must all fall inside ``values``; partitions in ``values`` with no rows in
        ``data`` end up empty.
        """
        if not values:
            return self.current_snapshot_id(identifier)
        wanted = set(values)
        present = set(data.column(column).to_pylist()) if data.num_rows else set()
        stray = present - wanted
        if stray:
            raise ValueError(f"rows outside the replaced partitions: {sorted(stray)[:5]}")
        table = self.table(identifier)
        table.overwrite(
            self._conform(table, data),
            overwrite_filter=col_in(column, sorted(wanted)),
        )
        return self.current_snapshot_id(identifier)

    def overwrite_all(self, identifier: str, data: pa.Table) -> int | None:
        """Atomically replace the whole table's contents (snapshot models)."""
        table = self.table(identifier)
        table.overwrite(self._conform(table, data))
        return self.current_snapshot_id(identifier)

    # reads -----------------------------------------------------------------------------------

    def read(
        self,
        identifier: str,
        row_filter: BooleanExpression | None = None,
        snapshot_id: int | None = None,
        columns: Sequence[str] | None = None,
    ) -> pa.Table:
        table = self.table(identifier)
        scan_args: dict[str, Any] = {"row_filter": row_filter if row_filter is not None else AlwaysTrue()}
        if snapshot_id is not None:
            scan_args["snapshot_id"] = snapshot_id
        if columns is not None:
            scan_args["selected_fields"] = tuple(columns)
        return table.scan(**scan_args).to_arrow()

    # snapshots -------------------------------------------------------------------------------

    def current_snapshot_id(self, identifier: str) -> int | None:
        snapshot = self.table(identifier).current_snapshot()
        return None if snapshot is None else int(snapshot.snapshot_id)

    def snapshots(self, identifier: str) -> list[SnapshotInfo]:
        out = []
        for snap in self.table(identifier).snapshots():
            summary = snap.summary
            out.append(
                SnapshotInfo(
                    snapshot_id=int(snap.snapshot_id),
                    parent_id=None if snap.parent_snapshot_id is None else int(snap.parent_snapshot_id),
                    committed_at=datetime.fromtimestamp(snap.timestamp_ms / 1000, UTC),
                    operation=summary.operation.value if summary is not None else "unknown",
                    summary=dict(summary.additional_properties) if summary is not None else {},
                )
            )
        return out

    def rollback(self, identifier: str, snapshot_id: int) -> int | None:
        """Make ``snapshot_id`` current again; return the snapshot that was current before."""
        previous = self.current_snapshot_id(identifier)
        table = self.table(identifier)
        if snapshot_id not in {s.snapshot_id for s in self.snapshots(identifier)}:
            raise ValueError(f"{identifier} has no snapshot {snapshot_id}")
        table.manage_snapshots().set_current_snapshot(snapshot_id=snapshot_id).commit()
        return previous
