# Project Status

Living record for continuity between sessions. Update at every milestone. Only record results that
were actually produced.

Last updated 2026-12-06.

## Current phase

Round 18 (2026-12-05) met every held-out target: on 79 fresh faults top-3 root cause rose from
0.933 to 0.973 (overlapping faults 39 → 42 of 44) against round 17, with detection identical and the
planner unchanged (72 of 79 correct, 0 unwarranted; always-escalate 58). The two adopted planner
flags changed no held-out decision. [Round 18 results](benchmarks/RESULTS.md#round-18)

Round 17 enabled suppression of queue waits explained by measured slow tasks. The fresh pair saw
four false incidents instead of five, with 26 of 30 faults detected by both systems. The ranking
and planner candidates remain experimental after tying their fresh baselines. `evaluate-recovery`
now also reports whether proposed operations target faults represented in the incident.
[Round 17 results](benchmarks/RESULTS.md#round-17)

Phases 0–13 are built. Phase 11 is verified on Docker Compose and on Docker Desktop's Kubernetes,
both on this machine.

Fifteen rounds of campaigns have been scored:

- round 1: `tune` and `heldout`;
- round 2: `tune2` and `heldout2`, after the fixes for defects 1–4;
- round 3: `tune3` and `heldout3`, testing the fixes for defects 3, 4 and 7 (trial 14);
- round 4: `tune4` and `heldout4`, testing batch weighting, symptom inhibition and two planner fixes
  (trial 15);
- round 5: `tune5` and `heldout5`, testing seasonal volume detectors and directed incident grouping
  (trial 16);
- round 6: `tune6` and `heldout6`, testing a shared-compute ranker fix, a re-sent-records planner
  rule and grouping refinements (trial 17);
- round 7: `tune7` and `heldout7`, testing a fold ratio, a late-finish ranker fix and planner rules
  for late data and crashed ingest tasks (trial 18);
- round 8: `tune8`, `heldout8a` and `heldout8b` (twice the held-out size), testing a crash
  catch-up rule, a re-check of source shortfalls and a planned-event calendar (trial 19);
- round 9: `tune9`, `heldout9a` and `heldout9b`, testing a ranker change that explains away
  shared compute for places 2-3 (trial 20);
- round 10: `tune10`, `heldout10a` and `heldout10b`, testing a planner change that repairs one task
  and escalates the alerts outside its lineage, with a scoring change that credits both (trial 21);
- round 11: `tune11`, `heldout11a` and `heldout11b`, testing a scale floor for batch quantiles that
  move in steps (trial 22);
- round 12: `tune12`, `heldout12a` and `heldout12b`, testing a wider symptom inhibition for the
  orphan rules (trial 23);
- round 13: `tune13`, `heldout13a` and `heldout13b`, testing a planner change for late arrivals
  whose shortfall outlasts the incident (trial 24);
- round 14: `tune14`, `heldout14a` and `heldout14b`, testing input-symptom ranking and three recovery
  planner changes (trials 25–26);
- round 15: `tune15`, `heldout15a` and `heldout15b`, testing the same-hour alert gate and how the
  ranker treats waiting tasks (trials 27–28);
- round 17: `round17a` and `round17b` (small fresh pair), testing explained-wait suppression;
- round 18: `tune18`, `heldout18a` and `heldout18b`, testing failed-task explaining-away in the
  ranker, two planner checks, and a freshness floor (trials 31–33).

Both rounds met their pooled held-out targets. Round 14 raised top-three root-cause ranking from
70 to 72 out of 75 detected faults and tied its planner baseline. Round 15 cut false incidents
from 30 to 26 on its own pair and detected all 77 faults. Its planner tied round 14 at 71 correct
decisions and one unwarranted proposal under composite scoring, and 67 correct with five
unwarranted under strict scoring. The ranker put 36 of 42 overlapping faults in its top three and
all 35 isolated faults. See [the benchmark comparisons](benchmarks/RESULTS.md#rounds-14-and-15).

The campaigns were generated from `2cf2dc3` before either round's code existed. The following
development results cover the original 30 seen campaigns (1,038 faults):

| Trial | Change (flag) | Seen campaigns, before → after |
|---|---|---|
| 25 | Rank input symptoms at the input of a healthy build (`RELOCATE_INPUT_SYMPTOMS`) | top-1 755 → 878, top-3 948 → 969 |
| 26 | Planner: task timing, pre-incident level, task source (`TASK_TIMING`, `PRE_LEVEL`, `TASK_SOURCE`) | correct 938 → 944, unwarranted 6 → 6 |
| 27 | Same-hour gate for daily patterns (`SAME_HOUR_GATE`) | false incidents 532 → 417, precision 0.901 → 0.912, detected 1,010 → 1,009 |
| 28 | A task that only finished late is not blamed (`WAITING_IS_NOT_LATENCY`) | top-1 878 → 887, top-3 969 → 974, planner 944 → 946 |

All six flags passed their pooled rules after adding the corresponding tuning campaign. The
[trial log](research/TRIALS.md) records both selection decisions and the held-out protocol.

On `heldout13a` + `heldout13b` (77 faults) every target is met, but the change altered no held-out
decision: rule planner 0.909 for both systems against always-escalate 0.70, 0 unwarranted changes;
recall 0.97, alert precision 0.877, top-3 0.933 (overlapping 0.88). Its gain is in development and
tuning only: 864 → 868 correct decisions of 961.

On `heldout12a` + `heldout12b` (65 faults) every target is met, by small margins: alert precision
0.894 (round-11 system 0.892), false incidents per day 0.27 (0.28), recall 0.97, top-3 0.905 (both;
overlapping 0.78), rule planner 0.88 against always-escalate 0.69 with 1 unwarranted change. The
change removed 5 alerts on these faults, 2 of them true.

On `heldout11a` + `heldout11b` (73 faults) every target is met: alert precision 0.920 (round 10
system 0.897), false incidents per day 0.27 (0.38), recall 0.99, top-3 0.93 (one fault below round
10, the limit; overlapping 0.88 against 0.91), rule planner 0.88 against always-escalate 0.73 with
2 unwarranted changes. The planner is one decision worse than round 10 on these faults (0.89).

On `heldout10a` + `heldout10b` (75 faults) recall is 0.99, top-3 0.96 (overlapping 0.92) and the
rule planner 0.91 against always-escalate 0.71 with no unwarranted changes. **Alert precision is
0.846, under the 0.85 target**, with detection unchanged since round 7. Round 10's planner gains one
decision over round 9, and only under the new scoring; scored the old way the two are identical
here (67 of 75, one unwarranted change).

On `heldout9a` + `heldout9b` (76 faults) every target is met: recall 0.95, alert precision 0.898,
top-3 0.917 (round-8 system 0.903; overlapping 0.87 against 0.85), rule planner 0.80 against
always-escalate 0.67 with one unwarranted change (same as round 8). `heldout9b` alone has top-3
0.89. The planner's 0.80 is below its 0.89 on round 8's faults, with the same code.

On `heldout8a` + `heldout8b` (73 faults) every target is met: recall 0.97, alert precision 0.862,
top-3 0.96, rule planner 0.89 against always-escalate 0.70, no unwarranted changes. The round-7
system scores the same on detection and 0.86 on the planner.

On `heldout7` every target is met: recall 1.00, alert precision 0.873, top-3 0.94, rule planner
0.89 against always-escalate 0.69, no unwarranted changes. The round-6 system scores the same on
detection and top-3 on this campaign; round 7 gains one fault on top-1 (0.74 → 0.77) and one on
the planner (0.86 → 0.89).

A stress suite (`scripts/run_scenarios.py`, `datasentinel.simulation.stress`) runs the frozen system
under 12 operating conditions (traffic levels, declared and undeclared sales peaks, growth, noisy
lateness, overlap, fault length and spacing, short calibration). Its second run (`s2`, 229 faults,
round-9 system) shows:

- recall 0.97, top-3 0.94 (`s1`, round 7: 0.86), 0.90 or above in 11 of 12 conditions;
- the planner at 0.86 against 0.70 for always escalating, with 2 unwarranted changes (`s1`: 7);
- alert precision 0.38 under undeclared sales peaks, 0.74 when they are declared;
- `task_crash` planned correctly 10/19, `late_arrival` 7/16, `bad_transformation` 15/20.

Details: [`docs/benchmarks/RESULTS.md`](benchmarks/RESULTS.md). Results and target misses:
[`docs/benchmarks/RESULTS.md`](benchmarks/RESULTS.md).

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
| 9 | MLOps: append-only store (SQLite; PostgreSQL in the standard profile), model registry (candidate/champion/archived, promotion needs actor + reason + evidence), experiment tracking with code version, PSI input drift and alert-rate output drift, paired-bootstrap champion–challenger; `datasentinel model …` CLI; the API serves the champion | `mlops`, `cli/models.py`, `evaluation/challenger.py` |
| 10 | FastAPI control plane (viewer/operator/admin keys, hashed, rate-limited, Prometheus metrics); React dashboard | `api`, `dashboard/` |
| 11 | Standard profile on real infrastructure: Kafka event-log adapter, PostgreSQL catalogue and operational store, S3 warehouse (SeaweedFS), Debezium CDC into bronze and a silver current-state table; Compose stack; container image; Kubernetes manifests (kustomize) | `eventlog/kafka.py`, `ingestion/cdc.py`, `stores.py`, `deploy/`, `Dockerfile` |
| 12 | Research: MLP forecaster detector, learned RCA ranker (message-passing features + logistic regression), failure prediction, causal lineage discovery (Granger, correlation, partial correlation) | `detection/neural.py`, `rca/learned.py`, `detection/failure.py`, `lineage/discovery.py`, `evaluation/research_eval.py` |
| 13 | Throughput benchmark; three campaign rounds; results write-up with negative results | `benchmarks/`, `docs/benchmarks/` |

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
  - CDC in the cluster (2026-12-05, image rebuilt from `de09965`, fresh namespace): the
    `datasentinel-cdc` Job registered the `datasentinel-customers` connector in 45 s; connector and
    task report RUNNING. An insert and an update on `shop.public.customers` arrived on
    `cdc.public.customers` as `op: c` and `op: u` events (the update with its full before-image).
    The Job's pod receives only `DS_CDC_CONNECT_URL` and `DS_CDC_WAIT_SECONDS`, no password. All
    pods 0 restarts; the simulation Job also completed.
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

On 2026-11-29, without the Compose stack, **163 tests pass and 13 skip** (212 s). The 13 need live
infrastructure: 9 Kafka event-log cases, 2 PostgreSQL registry cases, the reproducibility test and
the CDC test. The PostgreSQL registry cases were run live against the Compose PostgreSQL on the same
day and pass.

The last full run with the Compose stack up, before round 3, had **158 tests pass in 372 s with none
skipped**. They cover
unit, property, integration, architecture, live Kafka, cross-infrastructure and live CDC tests. Line
and branch coverage is 81%.

That run had `DS_KAFKA_BOOTSTRAP` exported on purpose, to show that the platform's own environment
no longer leaks into tests (defect 11). To run the live tests, set `DS_TEST_KAFKA`, `DS_TEST_PG`,
`DS_TEST_S3`, `DS_TEST_S3_SECRET` and `DS_TEST_CONNECT`; the module docstrings give the values.

`ruff check`, `ruff format --check` and `mypy --strict` are clean.

CI runs the suite on Ubuntu and Windows × Python 3.12/3.13. A `standard-profile` job starts the
Compose stack, runs the live tests (and fails if any of them skip), builds the image and renders the
Kubernetes manifests.

## Headline results (round 13, held-out)

Detection and ranking are round 12's, the planner round 10's plus the trial 24 extended shortfall
(`EXTEND_SHORTFALL`), frozen (`53ead90`) before `heldout13a` and `heldout13b` were scored.

| Metric | Target | `heldout13a` + `heldout13b` (77 faults) | Round-12 system | Met? |
|---|---|---|---|---|
| Recovery decisions valid (rule planner, composite) | ≥ round 12, above always-escalate (0.70) | 0.91 (70 of 77) | 0.91 | Yes (tie) |
| Unwarranted changes (composite) | at most round 12 | 0 | 0 | Yes |
| Valid / unwarranted, strict scoring | reported | 68 / 2 | 68 / 2 | |
| Detection recall | ≥ 0.90 | 0.97 (75 of 77) | same | Yes |
| Alert precision | ≥ 0.85 | 0.877 (13a 0.933, 13b 0.838) | same | Yes |
| False incidents per day | reported | 0.37 | same | |
| Top-3 root cause | ≥ 0.90 | 0.933 (70 of 75) | same | Yes |
| Top-3, single / overlapping faults | — | 1.00 (33) / 0.88 (42) | same | |

Round 12 on `heldout12a` + `heldout12b`:

The planner and ranker are round 10's, detection round 11's plus the trial 23 orphan-rule
inhibition (`INHIBIT_PARENT_UPSTREAM`), frozen (`29cd078`) before `heldout12a` and `heldout12b`
were scored.

| Metric | Target | `heldout12a` + `heldout12b` (65 faults) | Round-11 system | Met? |
|---|---|---|---|---|
| Alert precision | ≥ 0.85 and above round 11 | 0.894 (12a 0.918, 12b 0.872) | 0.892 | Yes |
| Detection recall | ≥ 0.90 | 0.97 (63 of 65) | 0.97 | Yes |
| False incidents per day | not above round 11 | 0.27 | 0.28 | Yes |
| Top-3 root cause | ≥ 0.90, ≤ 1 fault below round 11 | 0.905 (57 of 63) | 0.905 | Yes |
| Top-3, single / overlapping faults | — | 0.96 (45) / 0.78 (18) | 0.96 / 0.78 | |
| Top-1 root cause | — | 0.78 | 0.78 | |
| Recovery decisions valid (rule planner, composite) | above always-escalate (0.69) | 0.88 (57 of 65) | 0.86 (56) | Yes |
| Unwarranted changes (composite) | at most round 11 + 1 | 1 | 1 | Yes |
| Valid / unwarranted, strict scoring | reported | 57 / 1 | 56 / 1 | |

Round 11 on `heldout11a` + `heldout11b`:

The planner and ranker are round 10's. Detection adds the trial 22 step floor (`STEP_FLOOR`),
frozen (`15a6095`) before `heldout11a` and `heldout11b` were scored.

| Metric | Target | `heldout11a` + `heldout11b` (73 faults) | Round-10 system | Met? |
|---|---|---|---|---|
| Alert precision | ≥ 0.85 and above round 10 | 0.920 (11a 0.921, 11b 0.919) | 0.897 | Yes |
| Detection recall | ≥ 0.90 | 0.99 (72 of 73) | 0.99 | Yes |
| False incidents per day | not above round 10 | 0.27 | 0.38 | Yes |
| Top-3 root cause | ≥ 0.90, ≤ 1 fault below round 10 | 0.93 (67 of 72) | 0.94 (68) | Yes |
| Top-3, single / overlapping faults | — | 0.97 (38) / 0.88 (34) | 0.97 / 0.91 | |
| Top-1 root cause | — | 0.69 | 0.69 | |
| Recovery decisions valid (rule planner, composite) | above always-escalate (0.73) | 0.88 (64 of 73) | 0.89 (65) | Yes |
| Unwarranted changes (composite) | at most round 10 + 1 | 2 | 2 | Yes |
| Valid / unwarranted, strict scoring | reported | 63 / 3 | 64 / 3 | |

Round 10 on `heldout10a` + `heldout10b`:

Detection and root cause are round 9's. The planner adds the trial 21 change (`SPLIT_REMAINDER`),
frozen (`1b3ec71`) before `heldout10a` and `heldout10b` were scored.

| Metric | Target | `heldout10a` + `heldout10b` (75 faults) | Round-9 system | Met? |
|---|---|---|---|---|
| Detection recall | ≥ 0.90 | 0.99 (74 of 75) | 0.99 | Yes |
| Alert precision | ≥ 0.85 | 0.846 (10a 0.839, 10b 0.852) | 0.846 | **No** |
| False incidents per day | — | 0.48 | 0.48 | |
| Top-3 root cause | ≥ 0.90 | 0.96 (10a 0.97, 10b 0.95) | 0.96 | Yes |
| Top-3, single / overlapping faults | — | 1.00 (36) / 0.92 (38) | 1.00 / 0.92 | |
| Top-1 root cause | — | 0.80 | 0.80 | |
| Recovery decisions valid (rule planner, composite) | above always-escalate (0.71) and round 9 | 0.91 (68 of 75) | 0.89 (67) | Yes |
| Unwarranted changes (composite) | at most round 9 + 1 | 0 | 1 | Yes |
| Valid / unwarranted, strict scoring | reported | 67 / 1 | 67 / 1 | |

Round 9 on `heldout9a` + `heldout9b`:

Detection is the round-7 primary and the planner is round 8's. The ranker adds the trial 20
explain-away change, frozen (`f44da16`) before `heldout9a` and `heldout9b` were scored.

| Metric | Target | `heldout9a` + `heldout9b` (76 faults) | Round-8 system | Met? |
|---|---|---|---|---|
| Detection recall | ≥ 0.90 | 0.95 (72 of 76) | 0.95 | Yes |
| Alert precision | ≥ 0.85 | 0.898 (9a 0.921, 9b 0.864) | 0.898 | Yes |
| False incidents per day | — | 0.32 | 0.32 | |
| Top-3 root cause | ≥ 0.90 and ≥ round 8 | 0.917 (9a 0.94, 9b 0.89) | 0.903 | Yes |
| Top-3, single / overlapping faults | — | 0.97 (33) / 0.87 (39) | 0.97 / 0.85 | |
| Top-1 root cause | — | 0.75 | 0.75 | |
| Recovery decisions valid (rule planner) | unchanged | 0.80 (61 of 76), always-escalate 0.67 | 0.80 | Yes |
| Unwarranted changes (rule planner) | unchanged | 1 | 1 | Yes |

Round 8 on `heldout8a` + `heldout8b`:

| Metric | Target | `heldout8a` + `heldout8b` (73 faults) | Round-7 system | Met? |
|---|---|---|---|---|
| Detection recall | ≥ 0.90 | 0.97 (71 of 73) | 0.97 | Yes |
| Alert precision | ≥ 0.85 | 0.862 (8a 0.847, 8b 0.873) | 0.862 | Yes |
| False incidents per day | — | 0.46 | 0.46 | |
| Top-3 root cause | ≥ 0.90 | 0.96 (8a 0.97, 8b 0.94) | 0.96 | Yes |
| Top-3, single / overlapping faults | — | 1.00 (37) / 0.91 (34) | 1.00 / 0.91 | |
| Top-1 root cause | — | 0.77 | 0.77 | |
| Recovery decisions valid (rule planner) | above always-escalate (0.70) and round 7 | 0.89 (65 of 73) | 0.86 (63 of 73) | Yes |
| Unwarranted changes (rule planner) | at most round 7 + 1 | 0 | 0 | Yes |

Round 7 on `heldout7`: recall 1.00, alert precision 0.873, top-3 0.94, rule planner 0.89 against
0.69.

Round 6 on `heldout6`: recall 0.97, alert precision 0.893, false incidents 0.37 per day, top-3 0.89
(missed by one fault), rule planner 0.84 against 0.70.

Round 5 on `heldout5`: recall 1.00, alert precision 0.900, top-3 0.85, false incidents 0.49 per
day, rule planner 0.82 against 0.77.

Round 4 on `heldout4`: recall 0.94, alert precision 0.851, top-3 0.79, rule planner 0.80 against
0.74. LLM runs on `heldout4` (Gemma 4 12B, frozen prompts): the LLM planner scores 0.77 valid with 3
unwarranted changes, against the rule planner's 0.80 and 0; LLM diagnosis does not beat the
evidence ranker.

## Incomplete

| Item | Status |
|---|---|
| Multi-node standard profile | Not built: one broker, one PostgreSQL and one storage server, locally and in Kubernetes |
| Online recovery planning during campaigns | Built, opt-in (`campaign --online-recovery`, `208b978`): proposals are logged as each incident opens, never executed. Not yet scored against ground truth; it re-scores the full history every hour, so a 3-fault smoke campaign took 22 min |
| Campaign-scale execution benchmark | Not built: execution runs only in integration tests |
| Multi-agent investigation, RAG over runbooks | Not built |
| 1M / 10M records-per-day throughput; standard-profile throughput benchmark | Not run; only one measurement exists, 37 s per simulated day in the container |
| CDC source inside the simulated enterprise | The CDC path is verified on its own table; the enterprise's customers are still generated in-process |

## Known defects

| # | Defect | Status |
|---|---|---|
| 1 | Profiles taken before the committed write; gold values not monitored | **Fixed** (trial 9): bad transformations 3/3 detected on `heldout2` |
| 2 | No pre-incident snapshot survives for late recovery planning | **Fixed** (trial 9). A second bug was found and fixed in commit `8fcf372` (trial 13): unstamped snapshots disabled the daily tier. On the reruns, 0 decisions are retention-limited |
| 3 | Per-series false-alert budget gives about 1 false incident per day | **Partly fixed** (round 3). The incident budget's own estimate of false incidents was about twice the real rate, so it over-tightened. A fixed multiplier (1.5) chosen on tune sets halves false incidents on `heldout3` (0.96 → 0.40 per day) at recall 0.94. Round 4 adds batch weighting and symptom inhibition: alert precision 0.851 on `heldout4` at recall 0.94 (0.817 without). Round 5: 0.900 on `heldout5`, but directed grouping raises false incidents to 0.49 per day (0.32 without). Round 6 (trial 17): folding weak fragments and dropping lone weak alerts give 0.37 per day on `heldout6` against 0.71 for the round-5 system, precision 0.893 |
| 4 | Evidence ranker fitted to the fault catalogue | **Fixed for consumer lag** (`f58f462`). Consumer lag was read as a data-shape alert under a healthy ingest task, so the source was blamed. The unseen kind `stuck_partition` is now ranked first 2/2 on `heldout3` (0/3 on `heldout2`). Other unseen kinds may still be mis-ranked |
| 5 | Round-1 campaigns ran with the old `shipments_have_orders` window | Unchanged; detection excludes `rule_failed.*` |
| 6 | Sandbox simulates lakehouse steps only | **Fixed** (`543831e`). Reruns are dry-run against copies of their input and output tables and checkpoints, so a failing check stops a plan before real tables change. Ingest reruns are not dry-run (consuming moves offsets); their preconditions are checked |
| 7 | When the cause guess is wrong, the rule planner proposes rollbacks or reruns that are not warranted (4 on `tune2r`, 5 on `heldout2r`) | **Reduced** (`ceb491c`). A table is rebuilt only when its committed values moved. Unwarranted changes on `heldout3`: 2 against the round-2 planner's 5. Round 4 (`ec2abbb`) also monitors collapsed duplicates whatever the guessed cause and reruns gold only after a failed run: 0.80 against always-escalate 0.74 on `heldout4`, 0 unwarranted changes |
| 8 | Gemma 4 12B produces unusable output on incidents with many alerts (garbled evidence IDs, broken JSON): 4/24 and 3/36 recovery answers | Contained: every case was rejected by validation and escalated. Not fixed: the prompt is frozen after held-out |
| 9 | The earliest-alert baseline broke ties in set order, so its scores depended on the hash seed | **Fixed** (`120bf79`); round-2 files re-scored, primary metrics unchanged |
| 10 | Kafka poll waited its full 10 s timeout on every non-empty poll | **Fixed** (`67e1612`): contract tests 84.6 s → 8.7 s |
| 12 | Kafka deleted the platform's records by itself. Records carry simulated timestamps, and the broker's default 7-day retention deleted past-dated records at its next check (within 5 minutes; within 6 s on a broker checking every second). Kafka 4.1 also rejects records stamped over 1 hour in the future. Showed up as an intermittent CI failure | **Fixed** (`ae52c84`): the platform's topics are created with `retention.ms=-1` and no future-timestamp limit; retention stays with `apply_retention`. Regression test fails without the fix |
| 21 | Snapshot expiry never deleted files. `pyiceberg` expiry drops snapshots from the table metadata only, so every overwritten data file, manifest and manifest list stayed in storage: in a 90-day campaign 2.7 of 3.1 GB of table files (87%) were reachable from no snapshot | **Fixed** (2026-12-03): expiry now deletes the files that only the expired snapshots reached, as Iceberg's Java `expireSnapshots` does, so an uncommitted write is never touched. `scripts/remove_orphan_files.py` cleans finished campaigns; rescoring `heldout13a` after cleaning gives identical detection, root-cause and recovery results. A 20-day simulation takes 330 MB instead of 834 MB, with identical output, and runs 6% slower (1,724 s against 1,622 s) |
| 13 | New Kafka topics were not immediately usable: `create_topics` returns before brokers serve the partitions. 23 of 40 immediate offset queries failed with NOT_LEADER_FOR_PARTITION, and after a broker restart a new topic was briefly unknown | **Fixed** (`ae52c84`): `create_topic` waits for leaders, and offset queries retry those transient errors for up to 10 s. 40/40 on a warm and a just-restarted broker |
| 11 | Tests were not hermetic. Exporting `DS_KAFKA_BOOTSTRAP` (as the contract tests once required) moved every test onto one shared, unprefixed Kafka namespace. 3 tests failed on each other's leftover records, including the development side of the reproducibility check | **Fixed**: the contract tests use `DS_TEST_KAFKA`; an autouse fixture clears `DS_*` (except `DS_TEST_*`) and `.env` for every test. Verified by a full run with `DS_KAFKA_BOOTSTRAP` exported |
| 15 | Volume drops were mostly missed: partial drops (about half the rows for 3–6 hours) sat under a pooled threshold set by the noisiest series | **Fixed** (trial 16): seasonal detectors on row and record counts. 4/4 on `heldout5` (3/4 before) |
| 16 | Simultaneous faults merged into one incident: grouping joined any two tables linked by a lineage path, including paths through shared gold tables, so only one root cause could rank first | **Reduced** (trial 16): tables join only if one feeds the other. Overlapping top-3 on `heldout5` 0.77 (0.50 before); 5 of 22 still miss. Round-6 bridge splitting did not help: 0.82 on `heldout6`, same as the round-5 system |
| 17 | The ranker blamed shared compute when one crashed task made every task below it fail | **Fixed** (trial 17): compute needs four stressed tasks with no stressed task upstream. Top-1 on `heldout6` 0.75 (round 5: 0.67) |
| 18 | The rule planner escalated re-sent duplicate records whenever row counts also rose | **Fixed** (trial 17): `duplicate_events` 2/2 on `heldout6` (round 5: 1/2) |
| 19 | The rule planner is wrong on late-arriving data: 0/3 on `heldout5` and on `heldout6` | **Mostly fixed** (trials 18-19): late records with a catch-up burst are monitored, and a shortfall with nothing else wrong is re-checked 18 h after it starts. 4/6 on `heldout8a`+`heldout8b` (round-7 planner 2/6); the wait delays escalation of real volume drops by up to 18 h |
| 20 | The round-6 grouping (weak-fragment folding with bridge splitting) costs a single fault its top-3 place: one fault on `tune6`, one on `heldout6` | **Fixed** (trial 18): folding added a similar-weight noise alert that outranked a small real cause; a weak fragment now folds only into an incident 3× heavier. Single-fault top-3 1.00 on `heldout7` (the round-6 grouping also scores 1.00 there) |
| 14 | The rule planner monitored an ingest task that lags while its runs succeed (a stuck consumer), as if it would catch up on its next run | **Fixed after scoring** (`5528268`). Exposed once defect 4 was fixed: 2 `heldout3` decisions. Post-hoc on `heldout3`: 0.70, still below 0.73. Part of the round-4 planner that passed its test on `heldout4` |

## Technical debt

- The standard profile is single-node: one broker, one PostgreSQL, one storage server.
- `evaluate-recovery` and `evaluate-agents` are exercised end to end on campaigns, not in automated
  tests: a campaign-sized fixture is too slow for the suite.
- Hourly metric resolution sets the detection-latency floor and blurs alert order for RCA.
- Kafka topics created by the contract tests are not deleted. They are isolated by a per-run prefix.

## Next priorities

1. Diagnose the six overlapping faults that missed the top three on the round-15 pair. Check
   whether each miss stems from grouping or ranking, including late arrivals grouped with a
   value-changing fault. Use those failures as development cases. Freeze any candidate and compare
   it against round 15 on fresh campaigns with the same recovery guardrails.
2. For recovery misses, compare the actual proposed operations and strict scores, especially when
   the plan escalates one symptom and repairs another. Trial 29's incident split increased the
   number of unwarranted changes on the development campaigns.
3. Freshness-rule false alerts (about 200 over the seen campaigns). Inhibiting them after an alert
   on the same table in the previous day was tried and rejected: it drops 151 true alerts for 38
   false.
4. Improve alert precision during undeclared sales peaks (0.423 in `s3`). Investigate the baseline
   recall drop and the six unwarranted proposals under strict recovery scoring. The
   [round-18 stress report](benchmarks/RESULTS.md#stress-run-s3) compares all 12 scenarios with `s2`.
5. Score online recovery proposals against ground truth and make the hourly re-scoring incremental.

## Commits

See `git log --oneline`.
