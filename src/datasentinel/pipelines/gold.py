"""Silver → gold business models, computed with DuckDB over Arrow scans.

Partitioned models (daily revenue, shipment SLA) recompute only the dates their upstream silver task
touched. Snapshot models (inventory position, customer features) are rebuilt whole each run; they are
small and must reflect every movement.

Money is summed as DECIMAL: exact, and independent of the order DuckDB's parallel aggregation adds rows,
so the same seed always produces identical gold tables.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, timedelta
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc
from pyiceberg.expressions import BooleanExpression

from datasentinel.contracts import MetricPoint
from datasentinel.lakehouse import Lakehouse
from datasentinel.lakehouse.expressions import col_ge, col_in
from datasentinel.lakehouse.query import duck
from datasentinel.orchestration import TaskContext, TaskResult

FX_TO_SGD = {"SGD": 1.0, "USD": 1.35, "EUR": 1.45}

DAILY_REVENUE = pa.schema(
    [
        pa.field("event_date", pa.date32(), nullable=False),
        pa.field("channel", pa.string(), nullable=False),
        pa.field("orders", pa.int64(), nullable=False),
        pa.field("cancelled", pa.int64(), nullable=False),
        pa.field("units", pa.int64(), nullable=False),
        pa.field("gross_revenue_sgd", pa.float64(), nullable=False),
        pa.field("captured_sgd", pa.float64(), nullable=False),
        pa.field("payment_failure_rate", pa.float64()),
    ]
)
INVENTORY_POSITION = pa.schema(
    [
        pa.field("product_id", pa.string(), nullable=False),
        pa.field("warehouse_id", pa.string(), nullable=False),
        pa.field("on_hand", pa.int64(), nullable=False),
        pa.field("movements", pa.int64(), nullable=False),
        pa.field("last_movement_ts", pa.timestamp("us", tz="UTC"), nullable=False),
    ]
)
CUSTOMER_FEATURES = pa.schema(
    [
        pa.field("customer_id", pa.string(), nullable=False),
        pa.field("as_of", pa.timestamp("us", tz="UTC"), nullable=False),
        pa.field("orders_30d", pa.int64(), nullable=False),
        pa.field("spend_30d_sgd", pa.float64(), nullable=False),
        pa.field("failed_payments_30d", pa.int64(), nullable=False),
        pa.field("last_order_ts", pa.timestamp("us", tz="UTC"), nullable=False),
    ]
)
SHIPMENT_SLA = pa.schema(
    [
        pa.field("event_date", pa.date32(), nullable=False),
        pa.field("carrier", pa.string(), nullable=False),
        pa.field("shipments", pa.int64(), nullable=False),
        pa.field("delivered", pa.int64(), nullable=False),
        pa.field("on_time", pa.int64(), nullable=False),
        pa.field("on_time_rate", pa.float64()),
        pa.field("avg_delay_hours", pa.float64()),
    ]
)

GOLD_SCHEMAS = {
    "gold.daily_revenue": (DAILY_REVENUE, "event_date"),
    "gold.inventory_position": (INVENTORY_POSITION, None),
    "gold.customer_features": (CUSTOMER_FEATURES, None),
    "gold.shipment_sla": (SHIPMENT_SLA, "event_date"),
}


def ensure_gold_tables(lakehouse: Lakehouse) -> None:
    for identifier, (schema, partition) in GOLD_SCHEMAS.items():
        lakehouse.ensure_table(identifier, schema, partition_by=partition)


def _dates(ctx: TaskContext, *task_ids: str) -> set[date]:
    """Dates to recompute: what upstream silver tasks touched, plus any requested by run params."""
    out: set[date] = {date.fromisoformat(d) for d in ctx.params.get("dates", [])}
    for task_id in task_ids:
        result = ctx.upstream.get(task_id)
        if result is not None:
            out.update(date.fromisoformat(d) for d in result.meta.get("dates", []))
    return out


def _in(dates: Iterable[date]) -> BooleanExpression:
    return col_in("event_date", sorted(dates))


def _fx(con: Any) -> None:
    con.register("fx", pa.table({"currency": list(FX_TO_SGD), "rate": list(FX_TO_SGD.values())}))


def _gauges(entity: str, ctx: TaskContext, table: pa.Table, **values: float) -> tuple[MetricPoint, ...]:
    points = [
        MetricPoint(entity=entity, metric="rows_written", ts=ctx.interval_end, value=float(table.num_rows))
    ]
    points += [
        MetricPoint(entity=entity, metric=k, ts=ctx.interval_end, value=float(v)) for k, v in values.items()
    ]
    return tuple(points)


def _value_gauges(out: pa.Table) -> dict[str, float]:
    """Business values of the recomputed partitions, as ratios so they do not move with volume.

    Row counts alone cannot reveal a wrong price or amount; these can.
    """
    units = pc.sum(out.column("units")).as_py() or 0
    orders = pc.sum(out.column("orders")).as_py() or 0
    gross = pc.sum(out.column("gross_revenue_sgd")).as_py() or 0.0
    captured = pc.sum(out.column("captured_sgd")).as_py() or 0.0
    gauges = {}
    if units:
        gauges["revenue_per_unit"] = gross / units
    if orders:
        gauges["captured_per_order"] = captured / orders
    return gauges


class DailyRevenue:
    table = "gold.daily_revenue"

    def __init__(self, lakehouse: Lakehouse) -> None:
        self.lakehouse = lakehouse

    def __call__(self, ctx: TaskContext) -> TaskResult:
        order_dates = _dates(ctx, "silver_orders")
        payment_dates = _dates(ctx, "silver_payments")
        # A payment can land the day after its order (orders near midnight).
        dates = order_dates | payment_dates | {d - timedelta(days=1) for d in payment_dates}
        if not dates:
            return TaskResult(meta={"dates": []})
        orders = self.lakehouse.read("silver.orders", row_filter=_in(dates))
        payments = self.lakehouse.read(
            "silver.payments", row_filter=_in(dates | {d + timedelta(days=1) for d in dates})
        )
        con = duck()
        con.register("o", orders)
        con.register("p", payments)
        _fx(con)
        out = (
            con.sql(
                """
            WITH pay AS (
                SELECT order_id,
                       sum(CAST(amount AS DECIMAL(18, 2))) FILTER (WHERE status = 'captured') AS captured,
                       count(*) FILTER (WHERE status = 'failed') AS failed,
                       count(*) AS attempts
                FROM p GROUP BY order_id
            )
            SELECT o.event_date, o.channel,
                   count(*) AS orders,
                   count(*) FILTER (WHERE o.status = 'cancelled') AS cancelled,
                   coalesce(sum(o.quantity) FILTER (WHERE o.status = 'placed'), 0) AS units,
                   CAST(coalesce(sum(CAST(o.quantity * o.unit_price * fx.rate AS DECIMAL(18, 4)))
                       FILTER (WHERE o.status = 'placed'), 0) AS DOUBLE) AS gross_revenue_sgd,
                   CAST(coalesce(sum(pay.captured * CAST(fx.rate AS DECIMAL(9, 4))), 0) AS DOUBLE)
                       AS captured_sgd,
                   sum(pay.failed) / nullif(sum(pay.attempts), 0) AS payment_failure_rate
            FROM o
            JOIN fx USING (currency)
            LEFT JOIN pay USING (order_id)
            GROUP BY o.event_date, o.channel
            ORDER BY 1, 2
            """
            )
            .to_arrow_table()
            .cast(DAILY_REVENUE)
        )
        # Orders with a currency missing from the FX table drop out of the join above; count them so
        # the loss is visible rather than silent.
        unpriced = con.sql("SELECT count(*) FROM o ANTI JOIN fx USING (currency)").fetchall()[0]
        self.lakehouse.replace_partitions(self.table, out, "event_date", sorted(dates))
        return TaskResult(
            rows_in=orders.num_rows + payments.num_rows,
            rows_out=out.num_rows,
            metrics=_gauges(
                self.table,
                ctx,
                out,
                unpriced_orders=float(unpriced[0] if unpriced else 0),
                **_value_gauges(out),
            ),
            meta={"dates": [d.isoformat() for d in sorted(dates)]},
        )


class InventoryPosition:
    table = "gold.inventory_position"

    def __init__(self, lakehouse: Lakehouse) -> None:
        self.lakehouse = lakehouse

    def __call__(self, ctx: TaskContext) -> TaskResult:
        movements = self.lakehouse.read("silver.inventory")
        con = duck()
        con.register("m", movements)
        out = (
            con.sql(
                """
            SELECT product_id, warehouse_id, sum(delta) AS on_hand, count(*) AS movements,
                   max(movement_ts) AS last_movement_ts
            FROM m GROUP BY ALL ORDER BY 1, 2
            """
            )
            .to_arrow_table()
            .cast(INVENTORY_POSITION)
        )
        self.lakehouse.overwrite_all(self.table, out)
        negative = int(pc.sum(pc.less(out.column("on_hand"), 0)).as_py() or 0)
        return TaskResult(
            rows_in=movements.num_rows,
            rows_out=out.num_rows,
            metrics=_gauges(self.table, ctx, out, negative_positions=negative),
        )


class CustomerFeatures:
    table = "gold.customer_features"
    window = timedelta(days=30)

    def __init__(self, lakehouse: Lakehouse) -> None:
        self.lakehouse = lakehouse

    def __call__(self, ctx: TaskContext) -> TaskResult:
        since = (ctx.interval_end - self.window).date()
        orders = self.lakehouse.read("silver.orders", row_filter=col_ge("event_date", since))
        payments = self.lakehouse.read("silver.payments", row_filter=col_ge("event_date", since))
        con = duck()
        con.register("o", orders)
        con.register("p", payments)
        _fx(con)
        out = (
            con.sql(
                """
            SELECT o.customer_id,
                   CAST($as_of AS TIMESTAMPTZ) AS as_of,
                   count(*) FILTER (WHERE o.status = 'placed') AS orders_30d,
                   CAST(coalesce(sum(CAST(o.quantity * o.unit_price * fx.rate AS DECIMAL(18, 4)))
                       FILTER (WHERE o.status = 'placed'), 0) AS DOUBLE) AS spend_30d_sgd,
                   coalesce(sum(f.failed), 0) AS failed_payments_30d,
                   max(o.order_ts) AS last_order_ts
            FROM o
            JOIN fx USING (currency)
            LEFT JOIN (SELECT order_id, count(*) FILTER (WHERE status = 'failed') AS failed
                       FROM p GROUP BY order_id) f USING (order_id)
            WHERE o.order_ts < $as_of AND o.order_ts >= $as_of - INTERVAL 30 DAY
            GROUP BY o.customer_id
            ORDER BY 1
            """,
                params={"as_of": ctx.interval_end},
            )
            .to_arrow_table()
            .cast(CUSTOMER_FEATURES)
        )
        self.lakehouse.overwrite_all(self.table, out)
        return TaskResult(
            rows_in=orders.num_rows + payments.num_rows,
            rows_out=out.num_rows,
            metrics=_gauges(self.table, ctx, out),
        )


class ShipmentSla:
    table = "gold.shipment_sla"

    def __init__(self, lakehouse: Lakehouse) -> None:
        self.lakehouse = lakehouse

    def __call__(self, ctx: TaskContext) -> TaskResult:
        dates = _dates(ctx, "silver_shipments")
        if not dates:
            return TaskResult(meta={"dates": []})
        shipments = self.lakehouse.read("silver.shipments", row_filter=_in(dates))
        con = duck()
        con.register("s", shipments)
        out = (
            con.sql(
                """
            SELECT event_date, carrier,
                   count(*) AS shipments,
                   count(*) FILTER (WHERE status = 'delivered') AS delivered,
                   count(*) FILTER (WHERE status = 'delivered' AND delivered_ts <= promised_ts) AS on_time,
                   count(*) FILTER (WHERE status = 'delivered' AND delivered_ts <= promised_ts)
                       / nullif(count(*) FILTER (WHERE status = 'delivered'), 0) AS on_time_rate,
                   avg(epoch(delivered_ts - promised_ts) / 3600.0) FILTER (WHERE status = 'delivered')
                       AS avg_delay_hours
            FROM s GROUP BY ALL ORDER BY 1, 2
            """
            )
            .to_arrow_table()
            .cast(SHIPMENT_SLA)
        )
        self.lakehouse.replace_partitions(self.table, out, "event_date", sorted(dates))
        return TaskResult(
            rows_in=shipments.num_rows,
            rows_out=out.num_rows,
            metrics=_gauges(self.table, ctx, out),
            meta={"dates": [d.isoformat() for d in sorted(dates)]},
        )
