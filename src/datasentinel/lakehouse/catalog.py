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
from urllib.parse import unquote, urlparse

import pyarrow as pa
from pyiceberg.catalog.sql import SqlCatalog
from pyiceberg.exceptions import NamespaceAlreadyExistsError, NoSuchTableError
from pyiceberg.expressions import AlwaysTrue, BooleanExpression
from pyiceberg.table import Table

from datasentinel.lakehouse.expressions import col_in

NAMESPACES = ("bronze", "silver", "gold", "ops")
# Snapshot summary property naming the (possibly simulated) interval a commit wrote. Iceberg snapshot
# timestamps are wall-clock, so retention by data day reads this property when a writer sets it.
INTERVAL_PROPERTY = "datasentinel.interval-end"

# Old metadata.json files are deleted after each commit, keeping a short history; appends merge small
# manifests so scan planning does not grow with every hourly commit.
TABLE_PROPERTIES = {
    "write.metadata.delete-after-commit.enabled": "true",
    "write.metadata.previous-versions-max": "20",
    "commit.manifest-merge.enabled": "true",
    "commit.manifest.min-count-to-merge": "8",
}


def _local_path(location: str) -> Path:
    """A local warehouse path, given as a plain path or a ``file:`` URI."""
    if location.startswith("file:"):
        location = unquote(urlparse(location).path)
        if len(location) > 2 and location[0] == "/" and location[2] == ":":
            location = location[1:]  # /C:/... on Windows
    elif "://" in location:
        raise ValueError(f"orphan-file removal needs a local warehouse, not {location}")
    return Path(location).resolve()


@dataclass(frozen=True)
class SnapshotInfo:
    snapshot_id: int
    parent_id: int | None
    committed_at: datetime
    operation: str
    summary: dict[str, str]


class Lakehouse:
    def __init__(
        self,
        catalog_uri: str,
        warehouse: Path | str,
        name: str = "datasentinel",
        *,
        io_properties: dict[str, str] | None = None,
        keep_snapshots: int = 100,
        keep_daily_days: int = 90,
        expire_every: int = 10,
        delete_expired_files: bool = True,
    ) -> None:
        """Retention bounds metadata growth while keeping rollback points for recovery.

        The newest ``keep_snapshots`` snapshots are kept, plus the newest snapshot of each of the last
        ``keep_daily_days`` data days, so an incident found days later still has a pre-incident
        snapshot to roll back to (one per day is enough: rollback replays from the snapshot's
        recorded bronze checkpoint).
        """
        if isinstance(warehouse, Path):
            warehouse.mkdir(parents=True, exist_ok=True)
        self.catalog = SqlCatalog(name, uri=catalog_uri, warehouse=str(warehouse), **(io_properties or {}))
        self.keep_snapshots = keep_snapshots
        self.keep_daily_days = keep_daily_days
        self.expire_every = expire_every
        self.delete_expired_files = delete_expired_files
        self._manifest_files: dict[tuple[str, bool], frozenset[str]] = {}
        self._tables: dict[str, Table] = {}
        self._commits: dict[str, int] = {}
        for namespace in NAMESPACES:
            with contextlib.suppress(NamespaceAlreadyExistsError):
                self.catalog.create_namespace(namespace)

    def close(self) -> None:
        self.catalog.engine.dispose()

    # tables ----------------------------------------------------------------------------------

    def exists(self, identifier: str) -> bool:
        return bool(self.catalog.table_exists(identifier))

    def table(self, identifier: str) -> Table:
        """Cached handle. pyiceberg updates a handle in place when it commits through it."""
        table = self._tables.get(identifier)
        if table is None:
            table = self.catalog.load_table(identifier)
            self._tables[identifier] = table
        return table

    def refresh(self, identifier: str) -> Table:
        """Reload from the catalog, for example after another writer committed."""
        self._tables.pop(identifier, None)
        return self.table(identifier)

    def _committed(self, identifier: str) -> None:
        count = self._commits.get(identifier, 0) + 1
        self._commits[identifier] = count
        if count % self.expire_every == 0:
            self.expire_snapshots(identifier)

    def expire_snapshots(
        self, identifier: str, keep_last: int | None = None, keep_daily_days: int | None = None
    ) -> int:
        """Expire snapshots outside the retention tiers; never the current one or a referenced one."""
        keep = self.keep_snapshots if keep_last is None else keep_last
        daily = self.keep_daily_days if keep_daily_days is None else keep_daily_days
        if keep < 1:
            raise ValueError("keep_last must be at least 1")
        table = self.table(identifier)
        snapshots = sorted(table.snapshots(), key=lambda s: (s.timestamp_ms, s.sequence_number))
        current = table.current_snapshot()
        protected = {r.snapshot_id for r in table.metadata.refs.values()}
        if current is not None:
            protected.add(current.snapshot_id)
        protected |= _newest_per_day(snapshots, daily)
        doomed = [s for s in snapshots[:-keep] if s.snapshot_id not in protected]
        if doomed:
            expired = self._reachable(table, doomed, live_only=False)
            table.maintenance.expire_snapshots().by_ids([s.snapshot_id for s in doomed]).commit()
            if self.delete_expired_files:
                still_used = self._reachable(table, table.snapshots(), live_only=True)
                for path in sorted(expired - still_used):
                    with contextlib.suppress(FileNotFoundError):
                        table.io.delete(path)
        return len(doomed)

    def _reachable(self, table: Table, snapshots: Sequence[Any], *, live_only: bool) -> set[str]:
        """Manifest lists, manifests and data files the snapshots reach.

        ``pyiceberg`` expiry only drops snapshots from the metadata; their files stay in storage. The
        files reached only by expired snapshots are deleted, as Iceberg's Java ``expireSnapshots``
        does: a file an uncommitted write is producing is in no snapshot, so it is never touched.
        Manifests never change once written, so their entries are cached by path.
        """
        out: set[str] = set()
        for snap in snapshots:
            out.add(snap.manifest_list)
            for manifest in snap.manifests(table.io):
                out.add(manifest.manifest_path)
                key = (manifest.manifest_path, live_only)
                files = self._manifest_files.get(key)
                if files is None:
                    entries = manifest.fetch_manifest_entry(table.io, discard_deleted=live_only)
                    files = frozenset(e.data_file.file_path for e in entries)
                    self._manifest_files[key] = files
                out |= files
        return out

    def remove_orphan_files(self, identifier: str, *, dry_run: bool = False) -> tuple[int, int]:
        """Delete files under a local table's directory that no snapshot or kept metadata file reaches.

        For data written before expiry deleted files, or left by failed writes. It must not run while
        anything writes the table: a file being written is not reachable yet. Returns (files, bytes).
        """
        table = self.refresh(identifier)
        used = {_local_path(p) for p in self._reachable(table, table.snapshots(), live_only=True)}
        used.add(_local_path(table.metadata_location))
        used |= {_local_path(m.metadata_file) for m in table.metadata.metadata_log}
        root = _local_path(table.metadata.location)
        orphans = [f for f in root.rglob("*") if f.is_file() and f.resolve() not in used]
        size = sum(f.stat().st_size for f in orphans)
        if not dry_run:
            for f in orphans:
                f.unlink()
        return len(orphans), size

    def ensure_table(self, identifier: str, schema: pa.Schema, partition_by: str | None = None) -> Table:
        """Create the table if missing; otherwise check it still has every expected column."""
        try:
            table = self.table(identifier)
        except NoSuchTableError:
            table = self.catalog.create_table(identifier, schema=schema, properties=TABLE_PROPERTIES)
            if partition_by is not None:
                with table.update_spec() as spec:
                    spec.add_identity(partition_by)
            return self.refresh(identifier)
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
        self._committed(identifier)
        return self.current_snapshot_id(identifier)

    def replace_partitions(
        self,
        identifier: str,
        data: pa.Table,
        column: str,
        values: Sequence[date],
        properties: dict[str, str] | None = None,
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
            snapshot_properties=properties or {},
        )
        self._committed(identifier)
        return self.current_snapshot_id(identifier)

    def overwrite_all(self, identifier: str, data: pa.Table) -> int | None:
        """Atomically replace the whole table's contents (snapshot models)."""
        table = self.table(identifier)
        table.overwrite(self._conform(table, data))
        self._committed(identifier)
        return self.current_snapshot_id(identifier)

    def compact_partition(self, identifier: str, column: str, value: date) -> int:
        """Rewrite one partition's data files as a single file. Contents are unchanged.

        Returns the number of files replaced (0 when the partition already has at most one file).
        """
        table = self.table(identifier)
        files = [t for t in table.scan(row_filter=col_in(column, [value])).plan_files()]
        if len(files) <= 1:
            return 0
        data = self.read(identifier, row_filter=col_in(column, [value]))
        self.replace_partitions(identifier, data, column, [value])
        return len(files)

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


def _stamp(snapshot: Any) -> datetime | None:
    summary = snapshot.summary
    value = summary.additional_properties.get(INTERVAL_PROPERTY) if summary is not None else None
    return datetime.fromisoformat(value) if value else None


def _newest_per_day(snapshots: Sequence[Any], days: int) -> set[int]:
    """Ids of the newest snapshot of each of the last ``days`` data days.

    Days come from the interval stamp when writers set one. Snapshots without a stamp are dated by
    commit time only when *no* snapshot is stamped: mixing the two clocks would let one unstamped
    wall-clock commit make every simulated day look months old, and protect nothing.
    """
    if days < 1 or not snapshots:
        return set()
    stamped = [(t, s.snapshot_id) for s in snapshots if (t := _stamp(s)) is not None]
    dated = stamped or [
        (datetime.fromtimestamp(s.timestamp_ms / 1000, UTC), s.snapshot_id) for s in snapshots
    ]
    newest_day = max(t for t, _ in dated).date()
    best: dict[date, tuple[datetime, int]] = {}
    for when, snapshot_id in dated:
        day = when.date()
        if (newest_day - day).days >= days:
            continue
        if day not in best or when >= best[day][0]:
            best[day] = (when, snapshot_id)
    return {snapshot_id for _, snapshot_id in best.values()}
