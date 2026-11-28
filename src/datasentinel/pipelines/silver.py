"""Bronze → silver: semantic validation, quarantine, deduplication, incremental partition merge.

Each run reads only bronze rows past its checkpoint (per log partition), validates them against the
contract's semantic rules, and merges valid rows into every date partition they touch, keeping the
latest version of each business key. Re-reading rows (after a crash or replay) changes nothing,
because the merge is keyed: silver is idempotent under redelivery (ADR-0004).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc

from datasentinel.contracts import MetricPoint
from datasentinel.contracts.data_contract import DataContract, parse_timestamp
from datasentinel.lakehouse import Lakehouse
from datasentinel.lakehouse.catalog import INTERVAL_PROPERTY
from datasentinel.lakehouse.expressions import col_ge, col_in
from datasentinel.lakehouse.query import duck
from datasentinel.orchestration import TaskContext, TaskResult
from datasentinel.quality import profile_batch
from datasentinel.storage import OperationalStore

CONTRACTS_DIR = Path(__file__).with_name("contracts")
CHECKPOINT_PROPERTY = "datasentinel.bronze-checkpoint"

QUARANTINE_SCHEMA = pa.schema(
    [
        pa.field("_event_id", pa.string(), nullable=False),
        pa.field("_ingest_time", pa.timestamp("us", tz="UTC"), nullable=False),
        pa.field("event_date", pa.date32(), nullable=False),
        pa.field("reasons", pa.string(), nullable=False),
        pa.field("payload", pa.string(), nullable=False),
    ]
)


@dataclass(frozen=True)
class EntitySpec:
    name: str
    topic: str
    contract: DataContract
    # Timestamp field whose date partitions silver. It must not change between versions of a key,
    # so every version of a key lands in the same partition.
    partition_field: str

    @property
    def bronze_table(self) -> str:
        return f"bronze.{self.name}_raw"

    @property
    def silver_table(self) -> str:
        return f"silver.{self.name}"

    @property
    def quarantine_table(self) -> str:
        return f"silver.{self.name}_quarantine"

    def silver_schema(self) -> pa.Schema:
        base = self.contract.arrow_schema()
        return (
            base.append(pa.field("event_date", pa.date32(), nullable=False))
            .append(pa.field("_event_id", pa.string(), nullable=False))
            .append(pa.field("_ingest_time", pa.timestamp("us", tz="UTC"), nullable=False))
        )


def load_entities() -> dict[str, EntitySpec]:
    partition_fields = {
        "orders": "order_ts",
        "payments": "payment_ts",
        "inventory": "movement_ts",
        "shipments": "promised_ts",  # stable across created → in_transit → delivered
    }
    out = {}
    for name, field in partition_fields.items():
        contract = DataContract.load(CONTRACTS_DIR / f"{name}.yaml")
        out[name] = EntitySpec(name=name, topic=name, contract=contract, partition_field=field)
    return out


class SilverBuilder:
    def __init__(self, spec: EntitySpec, lakehouse: Lakehouse, store: OperationalStore) -> None:
        self.spec = spec
        self.lakehouse = lakehouse
        self.store = store
        self.checkpoint_name = f"silver:{spec.silver_table}"
        lakehouse.ensure_table(spec.silver_table, spec.silver_schema(), partition_by="event_date")
        lakehouse.ensure_table(spec.quarantine_table, QUARANTINE_SCHEMA, partition_by="event_date")

    def __call__(self, ctx: TaskContext) -> TaskResult:
        checkpoint: dict[str, int] = self.store.get_checkpoint(self.checkpoint_name) or {}
        bronze = self._new_bronze(checkpoint)
        entity = self.spec.silver_table
        if bronze.num_rows == 0:
            return TaskResult(
                metrics=self._metrics(ctx, read=0, valid=0, quarantined=0, late=0, partitions=0, dupes=0),
                meta={"dates": []},
            )
        valid, rejected = self._validate(bronze)
        valid_dates = sorted({r["event_date"] for r in valid})
        rejected_dates = sorted({r["event_date"] for r in rejected})
        new_valid = pa.Table.from_pylist(valid, schema=self.spec.silver_schema())
        dupes = 0
        advanced = _advance(checkpoint, bronze)
        # The checkpoint travels with the snapshot, so rolling back to a snapshot can restore the exact
        # bronze position it reflects and replay everything after it.
        stamp = {
            CHECKPOINT_PROPERTY: json.dumps(advanced, sort_keys=True),
            INTERVAL_PROPERTY: ctx.interval_end.isoformat(),
        }
        if valid_dates:
            merged, dupes = self._merge(
                self.spec.silver_table, new_valid, valid_dates, self.spec.contract.primary_key
            )
            self.lakehouse.replace_partitions(
                self.spec.silver_table, merged, "event_date", valid_dates, properties=stamp
            )
        if rejected_dates:
            new_rejected = pa.Table.from_pylist(rejected, schema=QUARANTINE_SCHEMA)
            merged_q, _ = self._merge(self.spec.quarantine_table, new_rejected, rejected_dates, "_event_id")
            self.lakehouse.replace_partitions(
                self.spec.quarantine_table, merged_q, "event_date", rejected_dates
            )
        self.store.set_checkpoint(self.checkpoint_name, advanced, ctx.interval_end)
        late = sum(1 for d in (r["event_date"] for r in valid) if d < ctx.interval_start.date())
        # The rows read from bronze, as validated: the task's *input*. What it committed is profiled
        # separately, after commit, by CommittedProfile on the silver table.
        profile = profile_batch(self.spec.bronze_table, new_valid, self.spec.contract, ctx.interval_end)
        ingest = new_valid.column("_ingest_time")
        ingest_range = (
            [pc.min(ingest).as_py().isoformat(), pc.max(ingest).as_py().isoformat()] if len(valid) else []
        )
        return TaskResult(
            rows_in=bronze.num_rows,
            rows_out=len(valid),
            metrics=self._metrics(
                ctx,
                read=bronze.num_rows,
                valid=len(valid),
                quarantined=len(rejected),
                late=late,
                partitions=len(valid_dates),
                dupes=dupes,
            )
            + tuple(profile),
            meta={
                "dates": [d.isoformat() for d in valid_dates],
                "entity": entity,
                "ingest_range": ingest_range,
            },
        )

    # steps -----------------------------------------------------------------------------------

    def _new_bronze(self, checkpoint: dict[str, int]) -> pa.Table:
        floor = min(checkpoint.values()) if checkpoint else 0
        rows = self.lakehouse.read(self.spec.bronze_table, row_filter=col_ge("log_offset", floor))
        if rows.num_rows == 0 or not checkpoint:
            return rows
        con = duck()
        con.register("b", rows)
        con.register(
            "ck",
            pa.table({"p": [int(k) for k in checkpoint], "o": list(checkpoint.values())}),
        )
        # Partitions never seen before have no checkpoint row and are read from offset 0.
        return con.sql(
            "SELECT b.* FROM b LEFT JOIN ck ON b.log_partition = ck.p WHERE b.log_offset >= COALESCE(ck.o, 0)"
        ).to_arrow_table()

    def _validate(self, bronze: pa.Table) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        contract = self.spec.contract
        timestamp_fields = [n for n, f in contract.fields.items() if f.type == "timestamp"]
        valid: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        columns = bronze.select(["event_id", "ingest_time", "event_time", "payload"]).to_pydict()
        for event_id, ingest_time, event_time, raw in zip(
            columns["event_id"],
            columns["ingest_time"],
            columns["event_time"],
            columns["payload"],
            strict=True,
        ):
            payload = json.loads(raw)
            reasons = contract.structural_errors(payload) + contract.semantic_errors(payload)
            partition_ts = parse_timestamp(payload.get(self.spec.partition_field) or "")
            if partition_ts is None:
                reasons.append(f"{self.spec.partition_field} unusable for partitioning")
            if reasons:
                rejected.append(
                    {
                        "_event_id": event_id,
                        "_ingest_time": ingest_time,
                        "event_date": (partition_ts or event_time).date(),
                        "reasons": "; ".join(reasons),
                        "payload": raw,
                    }
                )
                continue
            assert partition_ts is not None  # noqa: S101 - narrowed by the reasons check above
            row = dict(payload)
            for name in timestamp_fields:
                if row[name] is not None:
                    row[name] = parse_timestamp(row[name])
            row["event_date"] = partition_ts.date()
            row["_event_id"] = event_id
            row["_ingest_time"] = ingest_time
            valid.append(row)
        return valid, rejected

    def _merge(self, table: str, new: pa.Table, dates: Sequence[date], key: str) -> tuple[pa.Table, int]:
        """Union new rows with the existing rows of ``dates`` and keep the latest version per key."""
        existing = self.lakehouse.read(table, row_filter=col_in("event_date", dates))
        con = duck()
        con.register("new_rows", new)
        con.register("old_rows", existing.select(new.schema.names).cast(new.schema))
        order = (
            f'"{self.spec.contract.event_time_field}" DESC, _ingest_time DESC, _event_id DESC'
            if key != "_event_id"
            else "_ingest_time DESC"
        )
        merged = con.sql(
            f"""
            SELECT * EXCLUDE (rn) FROM (
                SELECT *, row_number() OVER (PARTITION BY "{key}" ORDER BY {order}) AS rn
                FROM (SELECT * FROM old_rows UNION ALL SELECT * FROM new_rows)
            ) WHERE rn = 1
            """  # noqa: S608 - identifiers come from the contract, not from data
        ).to_arrow_table()
        dupes = existing.num_rows + new.num_rows - merged.num_rows
        return merged.cast(new.schema), dupes

    def _metrics(
        self,
        ctx: TaskContext,
        *,
        read: int,
        valid: int,
        quarantined: int,
        late: int,
        partitions: int,
        dupes: int,
    ) -> tuple[MetricPoint, ...]:
        entity = self.spec.silver_table
        ts = ctx.interval_end
        values = {
            "bronze_rows_read": read,
            "rows_valid": valid,
            "rows_quarantined": quarantined,
            "quarantine_rate": quarantined / read if read else 0.0,
            "late_rows": late,
            "partitions_touched": partitions,
            "duplicates_merged": dupes,
        }
        return tuple(MetricPoint(entity=entity, metric=m, ts=ts, value=float(v)) for m, v in values.items())


class CommittedProfile:
    """Profiles the rows a silver task committed this interval, read back from the table.

    Profiling the in-memory batch describes the task's input; a defect in the transformation or the
    write only shows in what was stored, so data quality is measured on the committed rows.
    """

    def __init__(self, spec: EntitySpec, lakehouse: Lakehouse) -> None:
        self.spec = spec
        self.lakehouse = lakehouse
        self.upstream_task = f"silver_{spec.name}"

    def __call__(self, ctx: TaskContext) -> TaskResult:
        upstream = ctx.upstream.get(self.upstream_task)
        if upstream is None or "ingest_range" not in upstream.meta:
            return TaskResult()
        dates = [date.fromisoformat(d) for d in upstream.meta.get("dates", [])]
        ingest_range = upstream.meta["ingest_range"]
        schema = self.spec.silver_schema()
        rows = schema.empty_table()
        if dates and ingest_range:
            stored = self.lakehouse.read(self.spec.silver_table, row_filter=col_in("event_date", dates))
            kind = stored.schema.field("_ingest_time").type
            lo, hi = (pa.scalar(datetime.fromisoformat(t), kind) for t in ingest_range)
            ingest = stored.column("_ingest_time")
            rows = stored.filter(pc.and_(pc.greater_equal(ingest, lo), pc.less_equal(ingest, hi)))
        profile = profile_batch(self.spec.silver_table, rows, self.spec.contract, ctx.interval_end)
        return TaskResult(rows_in=rows.num_rows, metrics=tuple(profile))


def _advance(checkpoint: dict[str, int], bronze: pa.Table) -> dict[str, int]:
    out = dict(checkpoint)
    con = duck()
    con.register("b", bronze)
    for partition, max_offset in con.sql(
        "SELECT log_partition, max(log_offset) FROM b GROUP BY log_partition"
    ).fetchall():
        out[str(partition)] = max(out.get(str(partition), 0), int(max_offset) + 1)
    return out
