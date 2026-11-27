# ADR-0001: Native development profile instead of the containerised stack

- Status: accepted
- Date: 2026-11-28

## Context

The preferred stack (Kafka, Debezium, Spark, Flink, Airflow, Trino, MinIO, Marquez, Neo4j, Prometheus,
Grafana) needs a container runtime and a JVM. The development machine has neither, and no WSL.
Installing Docker Desktop requires WSL2, administrator rights and a reboot, which is the owner's call.

## Decision

Build a development profile that runs natively in Python. Each component sits behind a port with a
real local implementation:

| Preferred | Development adapter | Why it is enough here |
|---|---|---|
| Kafka | SQLite-backed partitioned log (`eventlog`) | Offsets, consumer groups, replay and DLQ are what the platform uses; volumes fit one machine |
| Spark / Trino | DuckDB + PyArrow over Iceberg scans | Single-node columnar engine, fast at the benchmark volumes |
| Iceberg REST catalog + MinIO | pyiceberg `SqlCatalog` on SQLite + local files | Real Iceberg tables: snapshots, time travel, schema evolution, rollback |
| Airflow | In-process orchestrator (`orchestration`) | Airflow does not run natively on Windows; owning the scheduler also makes fault injection exact |
| Marquez | OpenLineage-shaped run events in the operational store | Same event model, no server |
| Neo4j | NetworkX | Graphs here have hundreds of nodes |
| Prometheus / Grafana | `prometheus_client` exposition + the dashboard | Metrics stay scrapeable when Prometheus is available |
| Great Expectations | Own rule engine driven by data contracts | Contract-driven rules and metric history are needed for the detectors anyway |

## Consequences

- Nothing in the repository claims to run Kafka, Spark or Airflow until an adapter is tested against
  the real system.
- The event log guarantees at-least-once delivery only.
- Throughput numbers are for this adapter and do not predict Kafka throughput.
- The standard profile (Compose) and distributed profile (Kubernetes) remain planned work that needs a
  machine with Docker.
- Iceberg on Windows must use plain drive paths for the warehouse; `file:///C:/...` URIs fail in
  pyiceberg 0.12 (`/C:/...` path, WinError 123).
