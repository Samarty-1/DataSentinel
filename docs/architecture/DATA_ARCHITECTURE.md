# Data Architecture

## 1. Event log

The development event log (`eventlog.sqlite`) is a durable, partitioned, append-only log on SQLite in
WAL mode. It provides the Kafka concepts the platform needs:

| Concept | Implementation |
|---|---|
| Topic, partition | `(topic, partition)`; partition = stable hash of the record key, mod partition count |
| Offset | Monotonic per partition, assigned inside the append transaction |
| Consumer group | Committed offset per `(group, topic, partition)` |
| Replay | Reset a group's offsets to earliest, latest, a given offset, or a timestamp |
| Dead-letter queue | Topic `<topic>.dlq`; headers carry the error, attempt count and original coordinates |
| Retention | Delete records older than a configured age, per topic |
| Backpressure | Bounded poll batches; producers can be throttled on consumer lag |

**Delivery guarantee: at-least-once.** A consumer commits after processing, so a crash between
processing and commit redelivers records. End-to-end *effectively-once* results come from idempotent
sinks: every record carries an `event_id`, and silver tables deduplicate on it. Exactly-once is not
claimed.

## 2. Ingestion

Each connector yields `RawRecord`s (payload, source, event_id, event_time). The ingestion loop:

1. Validates the payload against the source's data contract (structure only; semantic checks run in
   the quality engine).
2. Sends records that fail to the DLQ with a reason, after bounded retries with exponential backoff for
   transient errors.
3. Writes valid records to bronze in batches, then commits the checkpoint (consumer offset or connector
   cursor). A batch is written before its checkpoint, so a crash can only repeat a batch.
4. Emits connector metrics: records in, records written, DLQ count, lag, batch latency.

Connector types: event log topics, files (CSV, JSON, Parquet), PostgreSQL incremental (cursor column),
REST (paged, rate limited).

Change data capture (standard profile, `ingestion/cdc.py`):

1. Debezium's PostgreSQL connector streams row changes from the source's write-ahead log to Kafka.
2. `CdcIngestion` appends one bronze row per change. The event id is built from the change's log
   sequence number (LSN), operation and key, so a change Debezium re-sends is counted once.
3. `CdcIngestion` then folds the change log into a silver current-state table: the latest change
   per key by LSN wins, and a delete removes the key.

Verified live against the Compose stack, including a full replay. The connector's database password
is resolved by the Connect worker from its environment (`${env:DS_PG_PASSWORD}`), never stored in the
connector config.

## 3. Medallion lakehouse

Apache Iceberg tables through pyiceberg's SQL catalog. Namespaces `bronze`, `silver`, `gold`, plus
`ops` for platform tables.

| Layer | Table pattern | Write mode | Contents |
|---|---|---|---|
| Bronze | `bronze.<source>_raw` | Append only | Raw JSON payload, `event_id`, `source`, `event_time`, `ingest_time`, `batch_id` |
| Silver | `silver.<entity>` | Overwrite of affected partitions | Typed, validated, deduplicated on business key (latest `event_time` wins) |
| Silver | `silver.<entity>_quarantine` | Append | Rows that failed validation, with reason codes |
| Gold | `gold.<model>` | Overwrite of affected partitions | Daily revenue, inventory positions, customer features, shipment SLA |

Partitioning: silver and gold by `day(event_time)`. Iceberg gives snapshots, time travel
(`snapshot_id`), schema evolution and `rollback_to_snapshot`, which recovery uses.

Late data: silver recomputes every partition touched by a batch, so a late event updates its own day
without a full rebuild. Each partition's watermark is recorded for freshness checks.

## 4. Synthetic enterprise data model

Entities: `customers`, `products`, `orders`, `order_items`, `payments`, `inventory_movements`,
`shipments`, `web_sessions`. Volumes follow daily and weekly seasonality with a growth trend and
configurable peak events, all generated from a seeded random generator.

Pipelines (orchestrator DAG `enterprise_hourly`):

```mermaid
flowchart LR
  o[orders topic] --> bo[bronze.orders_raw] --> so[silver.orders] --> gr[gold.daily_revenue]
  p[payments topic] --> bp[bronze.payments_raw] --> sp[silver.payments] --> gr
  so --> cf[gold.customer_features]
  sp --> cf
  i[inventory topic] --> bi[bronze.inventory_raw] --> si[silver.inventory_movements] --> ip[gold.inventory_position]
  so --> ip
  s[shipments topic] --> bs[bronze.shipments_raw] --> ss[silver.shipments] --> sla[gold.shipment_sla]
  so --> sla
  gr --> d1([Revenue dashboard])
  cf --> m1([Churn / fraud model])
  ip --> d2([Inventory dashboard])
```

Every task declares its inputs and outputs, which become observed lineage edges.

## 5. Data contracts

Contracts are versioned YAML files under `src/datasentinel/pipelines/contracts/`, one per source entity: fields,
types, nullability, accepted values, ranges, uniqueness keys, freshness SLA and owner. The ingestion
layer checks structure; the quality engine checks everything else. A contract change is a reviewed
change to that file; a producer sending a different shape is a contract violation.

## 6. Operational store

SQLite (development) or PostgreSQL (standard) via SQLAlchemy Core. Tables: `pipeline_runs`,
`task_runs`, `metric_points`, `quality_results`, `alerts`, `incidents`, `recovery_plans`,
`recovery_actions`, `audit_log`. The audit log is append-only.

The ground-truth store is a separate SQLite file under the simulation directory, never referenced by
the operational configuration.
