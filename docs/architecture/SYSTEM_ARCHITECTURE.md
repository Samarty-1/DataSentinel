# System Architecture

DataSentinel is a closed-loop data reliability system:

```
Observe → Detect → Predict → Investigate → Diagnose → Plan → Validate → Recover → Verify → Learn
```

It runs a synthetic enterprise (orders, payments, inventory, shipments), monitors that enterprise's
pipelines and data, injects controlled faults with a hidden ground-truth record, and measures how well
it detects, explains and repairs them.

## Environment the design is built for

Inspected 2026-11-28 (see `docs/PROJECT_STATUS.md` for the live record):

| Resource | Value |
|---|---|
| CPU | AMD Ryzen 5 5600, 6 cores / 12 threads |
| RAM | 32 GB |
| GPU | NVIDIA RTX 4070, 12 GB |
| OS | Windows 11 Pro, no WSL, no Docker, no JVM |
| Runtimes | Python 3.13, Node 24, Rust 1.99, Ollama, LM Studio, PostgreSQL 17 (local) |

No container runtime and no JVM means Kafka, Spark, Flink, Trino, Airflow, Marquez and Neo4j cannot run
here. The **development profile** therefore runs natively in Python, with each heavy component behind an
interface (a *port*) whose local implementation is real, not mocked. See ADR-0001.

## Deployment profiles

| Profile | Runs on | Components | Status |
|---|---|---|---|
| `development` | One machine, no containers | SQLite event log, Iceberg (pyiceberg SQL catalog, local files), DuckDB, in-process orchestrator, NetworkX, SQLite operational store | Built and tested here |
| `standard` | One machine with Docker | Kafka (KRaft), PostgreSQL (catalogue + operational store), SeaweedFS (S3), Debezium Connect | `deploy/compose`; being verified now that Docker runs |
| `distributed` | Kubernetes | Standard profile plus horizontally scaled workers | Planned (Phase 11) |

## Logical architecture

```mermaid
flowchart LR
  subgraph SIM[Simulation - not visible to operations]
    ENT[Synthetic enterprise<br/>workload generator]
    CHAOS[Chaos engine]
    GT[(Ground truth store)]
    CHAOS --> GT
  end

  subgraph DATA[Data platform]
    LOG[(Event log<br/>topics, partitions, offsets)]
    ING[Ingestion framework<br/>dedup, checkpoints, DLQ]
    ORC[Orchestrator<br/>DAG runs, retries, SLAs]
    LH[(Iceberg lakehouse<br/>bronze / silver / gold)]
  end

  subgraph OBS[Observability]
    TEL[Telemetry<br/>metrics, logs, run events]
    DQ[Data quality engine]
    MS[(Metrics store)]
    LIN[Lineage graph]
  end

  subgraph INTEL[Intelligence]
    AD[Anomaly detection]
    FP[Failure prediction]
    RCA[Root cause ranking]
    IMP[Impact analysis]
    AG[Agent workflow<br/>LLM, bounded tools]
  end

  subgraph REC[Recovery]
    POL[Policy engine]
    SBX[Sandbox validation]
    EXE[Deterministic executor]
  end

  ENT --> LOG --> ING --> LH
  CHAOS -. faults .-> ENT
  CHAOS -. faults .-> ORC
  ORC --> ING
  ORC --> LH
  ORC --> TEL
  LH --> DQ --> MS
  TEL --> MS
  ORC --> LIN
  MS --> AD --> RCA
  MS --> FP
  LIN --> RCA --> IMP
  LIN --> IMP
  RCA --> AG --> POL --> SBX --> EXE --> LH
  EXE --> ORC
  GT -. evaluation only .-> EVAL[Evaluation harness]
  AD --> EVAL
  RCA --> EVAL
  EXE --> EVAL
```

## Key design decisions

1. **Ports and adapters.** Domain code depends on interfaces (`EventLog`, `Catalog`, `MetricsStore`,
   `LLMClient`), never on a concrete broker or SDK. The development adapters are complete
   implementations with stated guarantees; production adapters are added only when they can be tested.
2. **Modular monolith first.** One Python package with strict internal boundaries (ADR-0002). A
   domain becomes a separate service only when workload isolation needs it.
3. **Simulated time.** The enterprise, the orchestrator and the detectors share an injectable clock,
   so 30 days of hourly pipelines run in seconds and every run is reproducible from a seed.
   Wall-clock latency is measured separately in `benchmarks/`.
4. **Ground truth is physically separate.** Fault records live in their own store under a path the
   operational configuration never contains, and an architecture test forbids operational packages
   from importing the simulation's ground-truth module (see `THREAT_MODEL.md`, T-07).
5. **LLMs propose, deterministic code disposes.** Agents return typed plans that reference
   allowlisted operations. Only the recovery executor acts, after policy checks (ADR-0005).
6. **Baselines before models.** Every ML or LLM component is compared against a statistical or
   rule-based baseline on the same held-out scenarios. Negative results are reported.

## Document map

| Document | Contents |
|---|---|
| `SERVICE_BOUNDARIES.md` | Package boundaries, allowed dependencies, ports |
| `DATA_ARCHITECTURE.md` | Event log, ingestion guarantees, medallion tables, contracts |
| `ML_ARCHITECTURE.md` | Detection, prediction, RCA, evaluation protocol |
| `AI_AGENT_ARCHITECTURE.md` | Agent workflow, tools, budgets, abstention |
| `RECOVERY_ARCHITECTURE.md` | Permission levels, plan lifecycle, rollback |
| `../threat-models/THREAT_MODEL.md` | Threats and controls |
| `../decisions/` | Architecture Decision Records |
