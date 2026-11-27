# Project Status

Living record for continuity between sessions. Update at every milestone. Only record results that
were actually produced.

Last updated 2026-11-28.

## Current phase

Phases 0–8 and 10 are built in the native development profile. Two 74–77-day fault campaigns
(`tune`, `heldout`) have been run and scored. Phases 9, 11 and 12 are not started, and phase 13 is
partial. Results and target misses: [`docs/benchmarks/RESULTS.md`](benchmarks/RESULTS.md).

Repository: private, https://github.com/Samarty-1/DataSentinel (created and pushed 2026-11-28).

## Environment (inspected 2026-11-28)

Ryzen 5 5600 (6C/12T), 32 GB RAM, RTX 4070 12 GB, 253 GB free disk, Windows 11 Pro.
Python 3.13.15, Node 24.20, Rust 1.99, Ollama 0.40.18 (no models pulled), LM Studio (server on port
1235, `gemma-4-12b-it-qat` used for agents), git 2.55.
Not available: Docker, WSL, Java, Terraform, Helm, kubectl.

Verified dependency versions: pyiceberg 0.12.0, duckdb 2.0.1, pyarrow 26.0.1, numpy 2.5.5,
pandas 3.1.1, scipy 1.18.1, statsmodels 0.15.0, scikit-learn 1.9.1, networkx 3.7, pydantic 2.14.4,
SQLAlchemy 2.1.9, FastAPI 0.165.0, pytest 9.2.0, hypothesis 6.170.22. Dashboard: React 19.3, Vite 8.4,
TypeScript 5.9.

## Completed

| Phase | Item | Evidence |
|---|---|---|
| 0 | Architecture, data, ML, agent and recovery docs; threat model; ADR-0001..0005; roadmap; backlog; benchmark plan | `docs/` |
| 1 | Core (config, simulated clock, IDs, logging, metrics, retry), typed contracts, lint/type/test config, CI workflow, architecture boundary tests | `src/datasentinel/core`, `contracts`, `tests/architecture` |
| 2 | SQLite partitioned event log (offsets, consumer groups, replay, DLQ, retention); contract-validated bronze ingestion with checkpoints; Iceberg bronze/silver/gold with snapshots, time travel, rollback, compaction and snapshot expiry; orchestrator with retries; seeded end-to-end reproducibility (identical gold tables) | `eventlog`, `ingestion`, `lakehouse`, `orchestration`, `pipelines`; property tests for no loss and per-partition order |
| 3 | Synthetic enterprise (orders, payments, inventory, shipments) with seasonality and growth; column profiles, YAML quality rules, task telemetry, health model; 30-day fault-free run | `simulation/enterprise.py`, `quality`, `observability`; `var/baseline-s42` |
| 4 | 13 fault types, isolated ground-truth store (import-forbidden outside simulation/evaluation), campaign planner with combined faults | `simulation/chaos.py`, `ground_truth.py`, `scenarios.py` |
| 5 | Observed lineage from runs, impact, four root-cause rankers | `lineage`, `incidents`, `rca` |
| 6 | Six causal detectors, k-of-n ensembles, per-entity Isolation Forest, false-alert-budget calibration; evaluation with known vs held-out reporting and bootstrap CIs | `detection`, `evaluation`; `docs/benchmarks/results/{tune,heldout}.json` |
| 7 | OpenAI-compatible local LLM client with budgets; evidence bundles with fenced untrusted text; three diagnosis strategies validated against evidence; prompt-injection probe; comparison with graph rankers | `agents`, `evaluation/agents_eval.py`; `results/agents-*.json` |
| 8 | Allowlisted operations with inverses, deny-by-default policy levels, sandbox, leases, idempotency, verification with time-travel bands, verified rollback, emergency stop, append-only audit; rule planner; closed-loop repair restores gold exactly; recovery-decision evaluation | `recovery`, `tests/integration/test_recovery.py`, `results/recovery-*.json` |
| 10 | FastAPI control plane (viewer/operator/admin keys, hashed, rate-limited, Prometheus metrics); React dashboard (command centre, incidents, lineage, recovery) verified in a headless browser against real API data | `api`, `dashboard/` |
| 13 (part) | Throughput benchmark; final campaign benchmarks; results write-up with negative results | `benchmarks/`, `docs/benchmarks/` |

## Tests and checks

As of commit `05f0d67` (unchanged since): 120 tests pass in 306 s (unit, property, integration, architecture), line+branch coverage 79%. `ruff check`, `ruff format --check` and `mypy --strict` are
clean. CI (lint, types, tests on Ubuntu and Windows × Python 3.12/3.13, pip-audit, dashboard build) is
green on GitHub Actions as of run 46083504751. The first run failed on an environment-dependent
mypy ignore in `lakehouse/expressions.py`, fixed in the next commit.

## Headline results

See `docs/benchmarks/RESULTS.md`. Primary configuration frozen before held-out scoring:

| Metric | Target | Held-out |
|---|---|---|
| Detection recall | ≥ 0.90 | 0.91 [0.79, 1.00]: met |
| Alert precision | ≥ 0.85 | 0.63: missed |
| Top-3 root cause | ≥ 0.90 | 0.74 [0.58, 0.90]: missed (0.88 single faults, 0.60 overlapping) |
| Recovery decisions valid | — | 0.71, no better than always-escalate (0.74) |
| Unauthorised operations | 0 | 0 |

## Incomplete / blocked

| Item | Status / reason |
|---|---|
| Phase 9 MLOps (experiment tracking, registry, drift monitoring, champion–challenger) | Not started |
| Phase 11 Compose / Kubernetes profiles, Kafka and Debezium adapters | Blocked: no Docker/WSL/JVM on this machine (ADR-0001); installing needs admin rights and a reboot (owner decision) |
| Phase 12 research (GNN RCA, causal discovery, deep detectors) | Not started |
| Failure prediction model (phase 6 item) | Not built |
| LLM recovery planner, multi-agent investigation, RAG over runbooks | Not built; only LLM diagnosis exists |
| Campaign-scale recovery *execution* benchmark | Not built; decisions are scored offline, execution only in integration tests |
| Stuck-partition fault | Not built (backlog C-3) |
| LICENSE | Owner decision |
| Public visibility | Owner decision (repository is private) |

## Known defects

| # | Defect | Effect | Remedy |
|---|---|---|---|
| 1 | Silver profiles are computed in-flight, before the committed write; gold is profiled for row counts only | Bad transformations can go undetected (missed 1 of 2 in each campaign) | Profile tables after commit; add gold value metrics (revenue per channel); rerun campaigns |
| 2 | Snapshot expiry keeps 100 snapshots (~4 days of hourly commits) and nothing protects a pre-incident snapshot | Offline recovery planning found no rollback point for any campaign incident | Tag a protected snapshot when an incident opens; plan online during campaigns |
| 3 | False-alert budget is per series | ~0.8 false incidents per day across 189 series on held-out | Calibrate to a platform-wide incident budget |
| 4 | Evidence RCA ranker was designed with knowledge of the fault catalogue | Top-1 0.40 on tune vs 0.25 on held-out single faults | New fault kinds in a future held-out set; simpler, less fitted features |
| 5 | Campaigns ran with the old `shipments_have_orders` rule window | Rule metrics in those campaigns are biased; detection excludes `rule_failed.*`, so scores are unaffected | Fixed in code (trial 4); verified on final tables only |
| 6 | Sandbox simulates lakehouse steps only | Reruns are not dry-run before execution | Rerun into a branch/staging table |

## Technical debt

- `evaluate-recovery` has unit tests for its plan-to-label mapping only; it was exercised end to end
  on the two campaigns, not in an automated test (a campaign-sized fixture is too slow for the suite).
- The held-out single/overlapping RCA split was produced by a one-off script, not by `evaluate`.
- The development profile is single-process; the event log and catalogue are SQLite.
- Hourly metric resolution sets the detection-latency floor and blurs alert order for RCA.

## Next priorities

1. Fix defect 1 (post-commit and gold value profiling) and defect 2 (protected incident snapshots);
   run a fresh campaign pair with new seeds, and add new fault kinds to the held-out set so the
   evidence ranker is tested on failure modes it was not designed around.
2. Replace the per-series alert budget with a platform-wide incident budget.
3. Online recovery planning during campaigns, scoring execution as well as decisions.
4. Owner decisions: licence, public visibility, Docker (unblocks phase 11).

## Commits

See `git log --oneline`. Main is linear apart from the phase-merge commits.
