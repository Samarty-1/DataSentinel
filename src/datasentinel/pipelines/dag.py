"""The enterprise's hourly DAG: ingest four topics, build and profile four silver tables, four gold models."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta

from datasentinel.contracts import MetricPoint
from datasentinel.core.clock import Clock
from datasentinel.eventlog.base import EventLog
from datasentinel.ingestion import BronzeIngestion
from datasentinel.lakehouse import Lakehouse
from datasentinel.orchestration import DAG, Task, TaskContext, TaskResult
from datasentinel.pipelines.gold import (
    CustomerFeatures,
    DailyRevenue,
    InventoryPosition,
    ShipmentSla,
    ensure_gold_tables,
)
from datasentinel.pipelines.silver import (
    CONTRACTS_DIR,
    CommittedProfile,
    EntitySpec,
    SilverBuilder,
    load_entities,
)
from datasentinel.quality import QualityChecks, QualityRules
from datasentinel.storage import OperationalStore

DAG_ID = "enterprise_hourly"

# Downstream consumers outside the lakehouse. They become leaf nodes of the lineage graph.
CONSUMERS = {
    "dashboard:revenue": ("gold.daily_revenue",),
    "dashboard:inventory": ("gold.inventory_position",),
    "dashboard:logistics": ("gold.shipment_sla",),
    "model:churn": ("gold.customer_features",),
}


@dataclass
class EnterprisePipelines:
    dag: DAG
    entities: dict[str, EntitySpec]
    ingestion: dict[str, BronzeIngestion] = field(default_factory=dict)


def _ingest_task(job: BronzeIngestion) -> Callable[[TaskContext], TaskResult]:
    def run(ctx: TaskContext) -> TaskResult:
        stats = job.run()
        if ctx.interval_start.hour == 0:
            # Yesterday's ingest partition is closed: compact its hourly files into one.
            yesterday = (ctx.interval_start - timedelta(days=1)).date()
            job.lakehouse.compact_partition(job.table, "ingest_date", yesterday)
        ts = ctx.interval_end
        metrics = tuple(
            MetricPoint(entity=job.table, metric=name, ts=ts, value=float(value))
            for name, value in (
                ("records_polled", stats.polled),
                ("records_written", stats.written),
                ("records_dead_lettered", stats.dead_lettered),
                ("dlq_rate", stats.dead_lettered / stats.polled if stats.polled else 0.0),
                ("consumer_lag", stats.lag_after),
            )
        )
        return TaskResult(rows_in=stats.polled, rows_out=stats.written, metrics=metrics)

    return run


def enterprise_dag(event_log: EventLog, lakehouse: Lakehouse, store: OperationalStore, clock: Clock) -> DAG:
    """The enterprise DAG on other resources: what the recovery sandbox dry-runs reruns against."""
    return build_enterprise_dag(event_log, lakehouse, store, clock).dag


def build_enterprise_dag(
    event_log: EventLog,
    lakehouse: Lakehouse,
    store: OperationalStore,
    clock: Clock,
    *,
    partitions: int = 4,
    batch_size: int = 5_000,
) -> EnterprisePipelines:
    entities = load_entities()
    pipelines = EnterprisePipelines(dag=DAG(DAG_ID, []), entities=entities)
    tasks: list[Task] = []
    for name, spec in entities.items():
        event_log.create_topic(spec.topic, partitions)
        job = BronzeIngestion(
            event_log,
            lakehouse,
            spec.contract,
            topic=spec.topic,
            bronze_table=spec.bronze_table,
            clock=clock,
            batch_size=batch_size,
        )
        pipelines.ingestion[name] = job
        tasks.append(
            Task(
                f"ingest_{name}",
                _ingest_task(job),
                inputs=(f"topic:{spec.topic}",),
                outputs=(spec.bronze_table,),
                retries=3,
            )
        )
        tasks.append(
            Task(
                f"silver_{name}",
                SilverBuilder(spec, lakehouse, store),
                upstream=(f"ingest_{name}",),
                inputs=(spec.bronze_table,),
                outputs=(spec.silver_table, spec.quarantine_table),
                retries=2,
            )
        )
        tasks.append(
            Task(
                f"profile_{name}",
                CommittedProfile(spec, lakehouse),
                upstream=(f"silver_{name}",),
                inputs=(spec.silver_table,),
                retries=1,
            )
        )
    ensure_gold_tables(lakehouse)
    tasks += [
        Task(
            "gold_daily_revenue",
            DailyRevenue(lakehouse),
            upstream=("silver_orders", "silver_payments"),
            inputs=("silver.orders", "silver.payments"),
            outputs=("gold.daily_revenue",),
        ),
        Task(
            "gold_customer_features",
            CustomerFeatures(lakehouse),
            upstream=("silver_orders", "silver_payments"),
            inputs=("silver.orders", "silver.payments"),
            outputs=("gold.customer_features",),
        ),
        Task(
            "gold_inventory_position",
            InventoryPosition(lakehouse),
            upstream=("silver_inventory",),
            inputs=("silver.inventory",),
            outputs=("gold.inventory_position",),
        ),
        Task(
            "gold_shipment_sla",
            ShipmentSla(lakehouse),
            upstream=("silver_shipments",),
            inputs=("silver.shipments",),
            outputs=("gold.shipment_sla",),
        ),
    ]
    tasks.append(
        Task(
            "quality_checks",
            QualityChecks(lakehouse, QualityRules.load(CONTRACTS_DIR.parent / "rules.yaml")),
            upstream=tuple(f"silver_{name}" for name in entities),
            inputs=tuple(spec.silver_table for spec in entities.values()),
            retries=1,
        )
    )
    pipelines.dag = DAG(DAG_ID, tasks)
    return pipelines
