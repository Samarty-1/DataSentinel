# Service Boundaries

DataSentinel starts as a **modular monolith**: one installable package, `datasentinel`, under `src/`,
with one subpackage per domain. The spec's monorepo tree describes logical boundaries; this document
maps them to code and records the deviations (ADR-0002).

## Packages

| Package | Responsibility | Spec mapping |
|---|---|---|
| `core` | Configuration, clock, IDs, errors, structured logging, metrics registry | `packages/core`, `packages/telemetry` |
| `contracts` | Pydantic models for events, data contracts, runs, alerts, incidents, plans | `packages/contracts`, `packages/event-schemas` |
| `eventlog` | Durable partitioned log: produce, consume, commit, replay, DLQ | Kafka (dev adapter) |
| `lakehouse` | Iceberg catalog access, medallion namespaces, snapshots, time travel | `data-platform/lakehouse` |
| `ingestion` | Connectors and the ingestion loop: validation, dedup, checkpoints, retries, DLQ | `services/ingestion`, `packages/connectors` |
| `orchestration` | DAG definitions, scheduler, task runner, retries, SLAs, run records | Airflow (dev adapter) |
| `pipelines` | The enterprise's bronze → silver → gold jobs | `data-platform/*-jobs`, dbt |
| `quality` | Rule engine, column and dataset metrics, contract checks | `services/data-quality` |
| `observability` | Metrics store, health model | `services/observability` |
| `lineage` | Observed lineage capture, dependency graph, impact and blast radius | `services/lineage-engine`, `packages/graph-intelligence` |
| `detection` | Statistical and ML anomaly detectors, ensemble, alerting | `services/anomaly-detection` |
| `prediction` | Failure prediction features and models | `services/failure-prediction` |
| `rca` | Root cause candidate ranking | `services/root-cause-analysis` |
| `incidents` | Alert grouping, incident lifecycle | `services/incident-management` |
| `agents` | LLM workflow, tools, prompts, guardrails | `artificial-intelligence/*` |
| `recovery` | Policy engine, plan validation, sandbox, executor, rollback | `services/recovery-engine`, `packages/policy-engine` |
| `simulation` | Synthetic enterprise, workloads, chaos faults, ground truth | `simulations/*`, `services/chaos-engine` |
| `evaluation` | Scoring against ground truth, experiment reports | `benchmarks/*`, `machine-learning/model-evaluation` |
| `storage` | Operational store: runs, checkpoints, metrics, plans, leases, audit log | `packages/core` (persistence) |
| `api` | FastAPI control plane | `apps/control-api` |
| `cli` | Command-line entry point | `apps/cli` |

The React dashboard lives in `dashboard/` (`apps/dashboard` in the spec).

## Dependency rules

Arrows point from a package to what it may import.

```mermaid
flowchart TD
  contracts --> core
  storage --> contracts
  eventlog --> contracts
  lakehouse --> core
  orchestration --> storage
  ingestion --> eventlog & lakehouse
  quality --> lakehouse & orchestration
  pipelines --> ingestion & quality
  observability --> storage
  lineage --> contracts
  detection --> storage
  incidents --> lineage
  rca --> incidents
  agents --> rca & storage
  recovery --> pipelines & quality & rca & incidents
  simulation --> pipelines & lineage
  evaluation --> simulation & detection & rca & agents
  api --> recovery & detection & observability
```

As built (2026-11-28): `quality` depends on `orchestration` because its checks run as a DAG task, and
`recovery` depends on `pipelines` for the silver checkpoint stamp it restores on rollback.

Hard rules, enforced by `tests/architecture/test_boundaries.py`:

1. No package outside `simulation` and `evaluation` may import `datasentinel.simulation.ground_truth`.
2. `core` and `contracts` import nothing from other `datasentinel` packages.
3. `agents` may not import `recovery.executor`; it can only submit plans to `recovery.service`.

## Ports

| Port | Development adapter | Production adapter (planned) |
|---|---|---|
| `EventLog` | `eventlog.sqlite.SqliteEventLog` | Kafka via `confluent-kafka` |
| Lakehouse catalog | pyiceberg `SqlCatalog` on SQLite | pyiceberg `SqlCatalog` on PostgreSQL, data on S3 (SeaweedFS locally) |
| `MetricsStore` | SQLite table | PostgreSQL / Prometheus remote read |
| `OperationalStore` | SQLite via SQLAlchemy | PostgreSQL via SQLAlchemy |
| `LLMClient` | Ollama / LM Studio HTTP | vLLM |
| `Clock` | `SimulatedClock` | `SystemClock` |
