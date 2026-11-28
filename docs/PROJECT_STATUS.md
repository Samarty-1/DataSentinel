# Project Status

Living record for continuity between sessions. Update at every milestone. Only record results that
were actually produced.

Last updated 2026-11-29.

## Current phase

Phases 0–13 are built. Phase 11 is verified on Docker Compose and on Docker Desktop's Kubernetes,
both on this machine.

Two campaign pairs have been run and scored:

- round 1: `tune` and `heldout`;
- round 2: `tune2` and `heldout2`, after the fixes for defects 1–4.

On `heldout2`, detection recall meets its target; alert precision and top-3 root cause miss theirs.
Results and target misses: [`docs/benchmarks/RESULTS.md`](benchmarks/RESULTS.md).

Repository: public, MIT licence, https://github.com/Samarty-1/DataSentinel.

## Environment (inspected 2026-11-29)

Hardware: Ryzen 5 5600 (6C/12T), 32 GB RAM, RTX 4070 12 GB, Windows 11 Pro.

Software:

- Python 3.13.15, Node 24.20, git 2.55.
- Docker Desktop with engine 29.9.3 on WSL2, installed and rebooted 2026-11-29. Kubernetes was
  enabled by the owner the same day: kind provisioning, v1.36.1, context `docker-desktop`. The
  bundled `kubectl` is used.
- LM Studio, server on port 1235, `gemma-4-12b-it-qat`. Load it with
  `lms load gemma-4-12b-it-qat -c 16384 --parallel 1`; the default 65536 × 4 load holds about
  12.8 GB while generating.
- No Java on the host: Kafka, Kafka Connect and Debezium run in containers.

Standard-profile images: `apache/kafka:4.1.0`, `postgres:17`, `chrislusf/seaweedfs:4.55` and
`quay.io/debezium/connect:3.2`. MinIO's images are no longer published, for any tag.

Verified Python dependency versions: pyiceberg 0.12.0, duckdb 2.0.1, pyarrow 26.0.1, numpy 2.5.5,
pandas 3.1.1, scipy 1.18.1, statsmodels 0.15.0, scikit-learn 1.9.1, networkx 3.7, pydantic 2.14.4,
SQLAlchemy 2.1.9, FastAPI 0.165.0, confluent-kafka 2.16.2, pytest 9.2.0, hypothesis 6.170.22.
Dashboard: React 19.3, Vite 8.4, TypeScript 5.9.

## Completed

| Phase | Item | Evidence |
|---|---|---|
| 0 | Architecture, data, ML, agent and recovery docs; threat model; ADR-0001..0005; roadmap; backlog; benchmark plan | `docs/` |
| 1 | Core (config, simulated clock, IDs, logging, metrics, retry), typed contracts, lint/type/test config, CI workflow, architecture boundary tests | `src/datasentinel/core`, `contracts`, `tests/architecture` |
| 2 | Partitioned event log (offsets, consumer groups, replay, DLQ, retention); contract-validated bronze ingestion; Iceberg bronze/silver/gold with snapshots, time travel, rollback, compaction and two-tier snapshot retention; orchestrator; seeded reproducibility | `eventlog`, `ingestion`, `lakehouse`, `orchestration`, `pipelines` |
| 3 | Synthetic enterprise; input and post-commit column profiles, gold value gauges, YAML quality rules, task telemetry, health model | `simulation/enterprise.py`, `quality`, `observability`, `pipelines` |
| 4 | 14 fault types, including `stuck_partition`, which only the held-out set uses; isolated ground-truth store; campaign planner with combined faults | `simulation/chaos.py`, `ground_truth.py`, `scenarios.py` |
| 5 | Observed lineage, impact, four root-cause rankers | `lineage`, `incidents`, `rca` |
| 6 | Seven causal detectors (incl. an MLP forecaster), ensembles, Isolation Forest, per-series and platform-wide incident budgets, failure prediction; evaluation with bootstrap CIs and a single/overlapping split | `detection`, `evaluation` |
| 7 | Local LLM client with budgets; evidence bundles with fenced untrusted text; three diagnosis strategies; prompt-injection probe; LLM recovery planner that picks from a code-built menu | `agents`, `evaluation/agents_eval.py`, `evaluation/recovery_eval.py` |
| 8 | Allowlisted operations with inverses, policy levels, sandbox, leases, idempotency, verification, verified rollback, emergency stop, append-only audit; rule planner; closed-loop repair restores gold exactly | `recovery`, `tests/integration/test_recovery.py` |
| 9 | MLOps: append-only SQLite store, model registry (candidate/champion/archived, promotion needs actor + reason + evidence), experiment tracking with code version, PSI input drift and alert-rate output drift, paired-bootstrap champion–challenger; `datasentinel model …` CLI; the API serves the champion | `mlops`, `cli/models.py`, `evaluation/challenger.py` |
| 10 | FastAPI control plane (viewer/operator/admin keys, hashed, rate-limited, Prometheus metrics); React dashboard | `api`, `dashboard/` |
| 11 | Standard profile on real infrastructure: Kafka event-log adapter, PostgreSQL catalogue and operational store, S3 warehouse (SeaweedFS), Debezium CDC into bronze and a silver current-state table; Compose stack; container image; Kubernetes manifests (kustomize) | `eventlog/kafka.py`, `ingestion/cdc.py`, `stores.py`, `deploy/`, `Dockerfile` |
| 12 | Research: MLP forecaster detector, learned RCA ranker (message-passing features + logistic regression), failure prediction, causal lineage discovery (Granger, correlation, partial correlation) | `detection/neural.py`, `rca/learned.py`, `detection/failure.py`, `lineage/discovery.py`, `evaluation/research_eval.py` |
| 13 | Throughput benchmark; two campaign rounds; results write-up with negative results | `benchmarks/`, `docs/benchmarks/` |

### Phase 11 verification (2026-11-29, Compose stack on this machine)

- **Event-log contract tests against Kafka:** all 19 pass. The same tests run against SQLite.
- **Cross-infrastructure reproducibility** (`tests/integration/test_standard_profile.py`): a seeded
  run on Kafka, PostgreSQL and S3 produces gold tables identical to the development profile's.
  Kafka topics, the Postgres catalogue and the S3 objects were checked to hold that run's data.
- **Live CDC** (`tests/integration/test_cdc_debezium.py`): the source ran a snapshot, inserts,
  updates (two in one transaction), deletes, and an insert and delete in one transaction. After
  that and a full replay, the silver table equals the source table row for row. The test removes
  its connector, replication slot and publication afterwards.
- **Container image** (`docker build`, 1.38 GB):
  - It ran one simulated day against the stack in 37 s.
  - It served the API with a read-only root filesystem: `/api/version` returned 200, an
    unauthenticated read returned 401, a keyed read returned data from Postgres, and the
    dashboard returned 200.
- **Kubernetes** (Docker Desktop, kind provisioning, v1.36.1, one node):
  - `kubectl apply -k deploy/k8s` on a fresh namespace starts every pod with 0 restarts. Both Jobs
    complete. Re-run with the image rebuilt after the Kafka fixes (defects 12, 13):
    - the cluster's topics are created with `retention.ms=-1`;
    - all 811 orders are still retained (earliest offset 0 on every partition);
    - the API checks below pass again.
  - The simulation Job ran one day on in-cluster Kafka, PostgreSQL and SeaweedFS. Its event counts
    (811 orders, 787 payments, 897 inventory, 1,398 shipments) are identical to the container run
    on Compose with the same seed.
  - The data is where it should be: Kafka holds the 811 orders, the catalogue lists 16 Iceberg
    tables, and the bucket holds 12.9 MB.
  - Through a port-forward the API returned version 200 (standard profile), 401 with no key or a
    wrong key, and with a viewer key 200 runs (all successful), health 200 and dashboard 200.
  - Connect is up with the Debezium PostgreSQL plugin.
  - First-apply problems, fixed:
    - Connect was OOM-killed: the image defaults to `-Xmx2G`, above the 1.5 GiB limit. Fixed with
      `HEAP_OPTS` and a 2 GiB limit.
    - The API crash-looped until PostgreSQL was ready. An init container now waits for each
      service to accept connections.
    - Kafka's heap is now set explicitly.
    - The bucket Job now waits for the storage server instead of failing.
  - kind mode cannot see locally built images. Load the image once with
    `docker save datasentinel:0.1.0 | docker exec -i desktop-control-plane ctr -n k8s.io images import -`.
  - The CDC connector was not exercised inside the cluster. CDC is verified on Compose, locally
    and in CI.

## Tests and checks

On 2026-11-29, with the Compose stack up, **158 tests pass in 372 s with none skipped**. They cover
unit, property, integration, architecture, live Kafka, cross-infrastructure and live CDC tests. Line
and branch coverage is 81%.

That run had `DS_KAFKA_BOOTSTRAP` exported on purpose, to show that the platform's own environment
no longer leaks into tests (defect 11). Without the stack, 10 tests skip: 8 Kafka contract cases,
the reproducibility test and the CDC test. To run them, set `DS_TEST_KAFKA`, `DS_TEST_PG`,
`DS_TEST_S3`, `DS_TEST_S3_SECRET` and `DS_TEST_CONNECT`; the module docstrings give the values.

`ruff check`, `ruff format --check` and `mypy --strict` are clean.

CI runs the suite on Ubuntu and Windows × Python 3.12/3.13. A `standard-profile` job starts the
Compose stack, runs the live tests (and fails if any of them skip), builds the image and renders the
Kubernetes manifests.

## Headline results (round 2, held-out)

The primary configuration is `rolling_z` with per-series thresholds and the evidence ranker. It was
frozen on `tune2` (trial 12) before `heldout2` was scored.

| Metric | Target | `heldout2` (37 faults) |
|---|---|---|
| Detection recall | ≥ 0.90 | 0.97 [0.92, 1.00]: met |
| Alert precision | ≥ 0.85 | 0.65: missed |
| Top-3 root cause | ≥ 0.90 | 0.89 [0.78, 0.97]: missed narrowly |
| Recovery decisions valid (fixed-retention rerun) | — | rule planner 0.57, LLM planner 0.68, always-escalate 0.65 |
| Unauthorised / prohibited operations | 0 | 0 |

## Incomplete

| Item | Status |
|---|---|
| CDC inside the Kubernetes deployment | Connect runs with the plugin; no connector registered in-cluster yet |
| Multi-node standard profile | Not built: one broker, one PostgreSQL and one storage server, locally and in Kubernetes |
| Online recovery planning during campaigns; campaign-scale execution benchmark | Not built: decisions are scored offline, and execution runs only in integration tests |
| Multi-agent investigation, RAG over runbooks | Not built |
| 1M / 10M records-per-day throughput; standard-profile throughput benchmark | Not run; only one measurement exists, 37 s per simulated day in the container |
| CDC source inside the simulated enterprise | The CDC path is verified on its own table; the enterprise's customers are still generated in-process |

## Known defects

| # | Defect | Status |
|---|---|---|
| 1 | Profiles taken before the committed write; gold values not monitored | **Fixed** (trial 9): bad transformations 3/3 detected on `heldout2` |
| 2 | No pre-incident snapshot survives for late recovery planning | **Fixed** (trial 9). A second bug was found and fixed in commit `8fcf372` (trial 13): unstamped snapshots disabled the daily tier. On the reruns, 0 decisions are retention-limited |
| 3 | Per-series false-alert budget gives about 1 false incident per day | **Partly addressed.** The platform-wide incident budget cuts false incidents from 1.09 to 0.13 per day on `tune2`, but recall falls to 0.73, below the gate, so it is not the primary |
| 4 | Evidence ranker fitted to the fault catalogue | **Still open.** Held-out top-1 is 0.44, and the unseen kind `stuck_partition` is ranked first 0/3 times (detected 3/3) |
| 5 | Round-1 campaigns ran with the old `shipments_have_orders` window | Unchanged; detection excludes `rule_failed.*` |
| 6 | Sandbox simulates lakehouse steps only | **Open**: reruns are not dry-run before execution |
| 7 | When the cause guess is wrong, the rule planner proposes rollbacks or reruns that are not warranted (4 on `tune2r`, 5 on `heldout2r`) | **Open.** With rollbacks now possible it scores below always-escalate. Fix: demand stronger evidence before a rollback, scored on a new campaign pair |
| 8 | Gemma 4 12B produces unusable output on incidents with many alerts (garbled evidence IDs, broken JSON): 4/24 and 3/36 recovery answers | Contained: every case was rejected by validation and escalated. Not fixed: the prompt is frozen after held-out |
| 9 | The earliest-alert baseline broke ties in set order, so its scores depended on the hash seed | **Fixed** (`120bf79`); round-2 files re-scored, primary metrics unchanged |
| 10 | Kafka poll waited its full 10 s timeout on every non-empty poll | **Fixed** (`67e1612`): contract tests 84.6 s → 8.7 s |
| 12 | Kafka deleted the platform's records by itself. Records carry simulated timestamps, and the broker's default 7-day retention deleted past-dated records at its next check (within 5 minutes; within 6 s on a broker checking every second). Kafka 4.1 also rejects records stamped over 1 hour in the future. Showed up as an intermittent CI failure | **Fixed** (`ae52c84`): the platform's topics are created with `retention.ms=-1` and no future-timestamp limit; retention stays with `apply_retention`. Regression test fails without the fix |
| 13 | New Kafka topics were not immediately usable: `create_topics` returns before brokers serve the partitions. 23 of 40 immediate offset queries failed with NOT_LEADER_FOR_PARTITION, and after a broker restart a new topic was briefly unknown | **Fixed** (`ae52c84`): `create_topic` waits for leaders, and offset queries retry those transient errors for up to 10 s. 40/40 on a warm and a just-restarted broker |
| 11 | Tests were not hermetic. Exporting `DS_KAFKA_BOOTSTRAP` (as the contract tests once required) moved every test onto one shared, unprefixed Kafka namespace. 3 tests failed on each other's leftover records, including the development side of the reproducibility check | **Fixed**: the contract tests use `DS_TEST_KAFKA`; an autouse fixture clears `DS_*` (except `DS_TEST_*`) and `.env` for every test. Verified by a full run with `DS_KAFKA_BOOTSTRAP` exported |

## Technical debt

- The standard profile is single-node: one broker, one PostgreSQL, one storage server.
- The model registry and experiment store are SQLite files under the data directory, even in the
  standard profile. In Kubernetes they do not survive a pod restart.
- `evaluate-recovery` and `evaluate-agents` are exercised end to end on campaigns, not in automated
  tests: a campaign-sized fixture is too slow for the suite.
- Hourly metric resolution sets the detection-latency floor and blurs alert order for RCA.
- Kafka topics created by the contract tests are not deleted. They are isolated by a per-run prefix.

## Next priorities

1. Rule planner: require stronger evidence before a rollback (defect 7). Score it on a new
   tune/held-out pair; the current held-out sets have now been seen.
2. A platform-wide budget that keeps recall at or above 0.90, e.g. per-tier budgets, on new
   campaigns.
3. Online recovery planning and execution during campaigns.
4. Multi-agent investigation and RAG over runbooks.

## Commits

See `git log --oneline`.
