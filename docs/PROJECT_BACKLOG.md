# Project Backlog

Status: `todo`, `doing`, `done`, `blocked`. IDs are stable; dependencies refer to IDs.

## Phase 1 — Foundation

| ID | Item | Depends on | Status |
|---|---|---|---|
| F-1 | `pyproject.toml`, src layout, ruff, mypy, pytest config | | done |
| F-2 | `core.config`: typed settings per profile, no secrets in code | F-1 | done |
| F-3 | `core.clock`: `SystemClock`, `SimulatedClock` | F-1 | done |
| F-4 | `core.ids`, `core.errors`, structured JSON logging | F-1 | done |
| F-5 | `core.metrics`: in-process registry with Prometheus exposition | F-1 | done |
| F-6 | `contracts`: records, runs, metric points, alerts, incidents | F-1 | done |
| F-7 | Architecture boundary test | F-1 | done |
| F-8 | GitHub Actions workflow (lint, types, tests) | F-1 | done |

## Phase 2 — Data platform

| ID | Item | Depends on | Status |
|---|---|---|---|
| D-1 | `SqliteEventLog`: produce, poll, commit, lag | F-* | done |
| D-2 | Replay (earliest, offset, timestamp), retention, DLQ | D-1 | done |
| D-3 | Property tests: no loss, per-partition order, at-least-once under crashes | D-2 | done |
| D-4 | Lakehouse: catalog factory, namespaces, append, partition overwrite, snapshots | F-* | done |
| D-5 | Data contracts (YAML) and structural validator | F-6 | done |
| D-6 | Ingestion loop: batch → bronze → commit; retries with backoff; DLQ | D-2, D-4, D-5 | done |
| D-7 | Orchestrator: DAG, topological run, retries, run records, SLA | F-* | done |
| D-8 | Enterprise pipelines bronze → silver → gold | D-6, D-7 | done |
| D-9 | End-to-end test: source → gold, reproducible by seed | D-8 | done |

## Phase 3 — Synthetic enterprise and observability

| ID | Item | Depends on | Status |
|---|---|---|---|
| S-1 | Enterprise generator with seasonality, growth, peaks | D-1 | done |
| S-2 | Quality engine: rules from contracts + metric collection | D-8 | done |
| S-3 | Metrics store and health model | S-2 | done |
| S-4 | 30-day fault-free run with metrics | S-1..S-3 | done |

## Phase 4 — Chaos

| ID | Item | Depends on | Status |
|---|---|---|---|
| C-1 | Fault framework, ground-truth store (isolated) | S-4 | done |
| C-2 | Data faults: schema drift, nulls, duplicates, volume drop, distribution drift, late events, invalid timestamps | C-1 | done |
| C-3 | Pipeline faults: task crash, slowdown, stuck partition, bad transformation | C-1 | done (no stuck-partition fault; resource pressure added instead) |
| C-4 | Scenario catalogue, known and held-out sets | C-2, C-3 | done |

## Later phases

Tracked as phases in `IMPLEMENTATION_ROADMAP.md`; broken into items when their predecessors are done.
