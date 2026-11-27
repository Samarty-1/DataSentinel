# Implementation Roadmap

Phases run in dependency order. Each has acceptance criteria that are checked by tests or by a
reproducible command before the phase is marked done in `PROJECT_STATUS.md`.

| Phase | Scope | Acceptance criteria |
|---|---|---|
| 0 | Architecture and planning | Architecture docs, threat model, ADRs, backlog, benchmark plan committed |
| 1 | Foundation | Package installs; config, clock, IDs, logging, metrics; contracts; lint, types and tests pass in CI config; architecture boundary test |
| 2 | Data platform | Event log with at-least-once, replay and DLQ (property tests); ingestion with dedup and checkpoints; Iceberg medallion; orchestrator with retries; one command moves data source → gold reproducibly |
| 3 | Synthetic enterprise and observability | Seeded enterprise with seasonality; quality engine; metrics store; health model; 30 simulated days run fault-free |
| 4 | Chaos engineering | ≥ 10 fault types with ground truth in an isolated store; same seed gives identical faults and data |
| 5 | Lineage and graph | Observed lineage from runs; impact and blast radius; graph RCA baselines with top-k accuracy |
| 6 | Statistical and ML intelligence | Detector suite; scenario evaluation with known vs held-out reporting; failure prediction baseline with calibration |
| 7 | AI agents | Local LLM client; evidence bundles; single-call and multi-step agents; compared to graph baseline; injection tests |
| 8 | Recovery | Policy engine, sandbox, executor, rollback; closed-loop demo; unsafe-plan rejection demo |
| 9 | MLOps | Experiment tracking, model registry, drift monitoring, champion–challenger |
| 10 | API and dashboard | FastAPI control plane with roles; React dashboard on real API data |
| 11 | Distributed deployment | Compose and Kubernetes manifests; Kafka adapter tested against a real broker |
| 12 | Advanced research | GNN, causal methods, deep detectors, only against baselines |
| 13 | Hardening and release | Security review, resilience tests, final benchmarks, release |

## Blockers known at Phase 0

| Blocker | Affects | Workaround |
|---|---|---|
| No Docker, WSL or JVM | Kafka, Spark, Flink, Trino, Airflow, Marquez, Neo4j, standard profile, Phase 11 | Native development profile (ADR-0001). Installing Docker Desktop needs WSL2, admin rights and a reboot: an owner decision |
| No LLM pulled in Ollama | Phase 7 | Pull a model when Phase 7 starts |
| No GitHub repository yet | Pushing, PRs, CI runs | Work is committed locally on phase branches; the owner decides when to create the repository |
