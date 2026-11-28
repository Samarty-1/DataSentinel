# DataSentinel

A data reliability platform that watches a running data platform, notices when its data or pipelines go
wrong, works out where the problem started, and repairs what it can safely repair, then proves how
well it did all of that against faults it injected itself and kept hidden from its own detectors.

```
Observe → Detect → Investigate → Diagnose → Plan → Validate → Recover → Verify → Learn
```

## Why

Data incidents rarely announce themselves. A producer renames a field, a deploy scales a price column by
ten, a source goes quiet at 3 a.m., and the dashboards keep rendering wrong numbers. DataSentinel
treats that as an engineering problem with measurable answers: how many injected faults are caught,
how fast, with how many false alarms, how often the root cause is ranked first, and whether automated
repair actually restores the data.

## What it does

| Layer | What is built |
|---|---|
| Data platform | Synthetic e-commerce enterprise (orders, payments, inventory, shipments) with seasonality, growth and late data; a durable partitioned event log; contract-validated ingestion with a DLQ; an **Apache Iceberg** medallion lakehouse (bronze / silver / gold) with snapshots, time travel and rollback; a dependency-aware orchestrator |
| Observability | Column profiles of every batch, YAML quality rules (referential integrity, uniqueness, freshness), task telemetry, an explainable health model |
| Chaos | 13 fault types (schema drift, nulls, duplicates, outages, value/category drift, invalid values, timestamp shifts, late data, crashes, slowdowns, resource pressure, bad transformations), with a **hidden ground-truth store** the detectors cannot import |
| Detection | Six causal statistical detectors, k-of-n ensembles and a per-entity Isolation Forest, calibrated to a false-alert budget |
| Diagnosis | Alert grouping by time and lineage; four root-cause rankers (earliest alert, coverage, personalised PageRank, evidence-weighted); LLM diagnosis with a local model, validated against the evidence |
| Recovery | Allowlisted operations with inverses, deny-by-default policy levels, sandbox validation, leases, idempotency, verification, verified rollback, emergency stop, append-only audit |
| Interfaces | FastAPI control plane with role-based keys and rate limiting; React dashboard |

## Results

Two fault campaigns of 74 and 77 simulated days were run: 26 tuning faults and 34 held-out faults,
16 of the held-out faults overlapping in pairs. The configuration was frozen before held-out scoring.
Held-out results, with bootstrap 95% intervals:

| | Target | Held-out | |
|---|---|---|---|
| Detection recall | ≥ 0.90 | 0.91 [0.79, 1.00] | met |
| Alert precision | ≥ 0.85 | 0.63 | missed |
| Top-3 root cause | ≥ 0.90 | 0.74 [0.58, 0.90] (0.88 for single faults) | missed |
| Recovery decision valid | — | 0.71, vs 0.74 for "always escalate" | no better than the trivial policy |
| Unauthorised recovery operations | 0 | 0 | met |
| LLM diagnosis (Gemma 4 12B, local) | — | top-1 0.32 vs 0.26 for the graph ranker; abstains on 48% | |
| Bronze ingestion | — | 21,400 records/s (event log produce 104,600/s) | |

Negative results are reported alongside the positive ones. Isolation Forest is the worst detector
tested. The best root-cause ranker overfits the faults it was designed on (top-1 falls from 0.40 to
0.25). Bad transformations can go unseen because profiles are taken before the committed write.
Snapshot expiry leaves only a four-day rollback window. Showing the LLM the graph ranking makes it
copy the ranking's mistakes. Full results, per-kind tables and threats to validity are in
[docs/benchmarks/RESULTS.md](docs/benchmarks/RESULTS.md). Raw JSON is in `docs/benchmarks/results/`.

## Quick start

Requirements: Python 3.12+, Node 20+ (dashboard only). No Docker, JVM or cloud account.

```bash
python -m venv .venv && .venv/Scripts/python -m pip install -e ".[dev,api]"   # (bin/ on Linux/macOS)

# 1. Run the enterprise fault-free for a week (about 7 minutes)
datasentinel simulate --data-dir var/demo --days 7 --seed 42

# 2. Run a fault campaign: 14-day warm-up, then spaced incidents (about an hour for 26 incidents)
datasentinel campaign --name tune --seed 101 --data-dir var/campaign-tune --truth var/truth/tune.db

# 3. Score detectors and root-cause ranking against the hidden ground truth
datasentinel evaluate --data-dir var/campaign-tune --truth var/truth/tune.db --out results/tune.json

# 4. Score the recovery planner's decisions
datasentinel evaluate-recovery --data-dir var/campaign-tune --truth var/truth/tune.db --out results/recovery.json

# 5. Compare LLM diagnosis (LM Studio or any OpenAI-compatible server) with the graph methods
datasentinel evaluate-agents --data-dir var/campaign-tune --truth var/truth/tune.db --out results/agents.json

# 6. Fit a detector model, check it for drift, compare a challenger, promote with evidence
datasentinel model fit --data-dir var/campaign-tune --calibration-days 14
datasentinel model fit --data-dir var/campaign-tune --calibration-days 14 --incidents-per-day 0.25
datasentinel model compare --data-dir var/campaign-tune --truth var/truth/tune.db --champion 1 --challenger 2 --out results/compare.json
datasentinel model promote --data-dir var/campaign-tune --version 2 --actor you --reason "..." --evidence <run id>
datasentinel model drift --data-dir var/campaign-tune

# 7. API and dashboard (incidents come from the champion model once one is promoted)
(cd dashboard && npm ci && npm run build)
DS_API_KEYS="viewer:choose-a-key,operator:another-key,admin:a-third-key" datasentinel serve --data-dir var/campaign-tune
```

Tests: `pytest` (unit, property, integration, architecture). Lint and types: `ruff check . && mypy`.

## Design in one page

- **Ports and adapters.** Kafka, Spark, Airflow, Trino and Neo4j are not runnable on the development
  machine (no Docker, no JVM), so each sits behind an interface with a real local implementation:
  a SQLite event log with offsets, consumer groups, replay and DLQ; DuckDB over Iceberg scans; an
  in-process orchestrator; NetworkX. Nothing claims to run Kafka. ([ADR-0001](docs/decisions/0001-native-development-profile.md))
- **Delivery semantics.** At-least-once into bronze; silver is idempotent under redelivery because it
  merges on keys. Property tests check no loss and per-partition order under crashes. ([ADR-0004](docs/decisions/0004-at-least-once-with-idempotent-sinks.md))
- **Simulated time.** One seed reproduces every event, fault, run and metric; same seed, identical gold
  tables (money is summed as DECIMAL so parallel aggregation order cannot change it). ([ADR-0003](docs/decisions/0003-simulated-time.md))
- **No leakage.** Detectors only see the past (property-tested); thresholds come from a calibration
  window that precedes every scored point; the ground-truth module is import-forbidden outside
  simulation and evaluation (architecture test).
- **LLMs propose, code disposes.** Agents return typed hypotheses that must cite real evidence IDs;
  plans can only name allowlisted operations; the policy engine computes risk itself and ignores what
  a plan claims. ([ADR-0005](docs/decisions/0005-llm-proposes-deterministic-executes.md))

## Repository map

```
src/datasentinel/
  core/ contracts/ storage/      config, clock, IDs, logging, metrics; typed records; operational store
  eventlog/ ingestion/ lakehouse/ orchestration/ pipelines/   the data platform
  quality/ observability/ lineage/                             data quality, health, lineage graph
  detection/ incidents/ rca/                                   detectors, alert grouping, root-cause ranking
  agents/ recovery/                                            LLM diagnosis; policy, sandbox, executor
  simulation/ evaluation/                                      enterprise, chaos, ground truth; scoring
  api/ cli/                                                    FastAPI control plane; command line
dashboard/                                                     React + TypeScript dashboard
docs/                                                          architecture, ADRs, threat model, results
benchmarks/                                                    throughput benchmark
tests/                                                         unit, integration, property, architecture
```

## Limitations

See [docs/PROJECT_STATUS.md](docs/PROJECT_STATUS.md) for the full list. The most important: all
results come from a synthetic enterprise whose faults were designed by the same author as the
detectors and root-cause heuristics, so they measure the platform against known failure modes, not
against the open world. The containerised and Kubernetes deployment profiles are designed but not
built, because the development machine has no container runtime.

## Licence

MIT, see [LICENSE](LICENSE).
