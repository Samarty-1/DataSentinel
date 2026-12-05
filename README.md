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
| Observability | Input and post-commit column profiles, gold value gauges, YAML quality rules (referential integrity, uniqueness, freshness), task telemetry, an explainable health model |
| Chaos | 14 fault types (schema drift, nulls, duplicates, outages, value/category drift, invalid values, timestamp shifts, late data, crashes, slowdowns, resource pressure, bad transformations, stuck partitions), with a **hidden ground-truth store** the detectors cannot import |
| Detection | Seven causal detectors (six statistical, one MLP forecaster), k-of-n ensembles and a per-entity Isolation Forest, calibrated per series or to a platform-wide incident budget; failure prediction |
| Diagnosis | Alert grouping by time and lineage; four root-cause rankers (earliest alert, coverage, personalised PageRank, evidence-weighted) plus a learned ranker; LLM diagnosis with a local model, validated against the evidence; causal lineage discovery |
| Recovery | Allowlisted operations with inverses, deny-by-default policy levels, sandbox validation, leases, idempotency, verification, verified rollback, emergency stop, append-only audit; a rule planner and an LLM planner that can only pick from a code-built menu |
| MLOps | Model registry with evidence-gated promotion and rollback, experiment tracking, input and output drift, paired-bootstrap champion–challenger |
| Deployment | Development profile with no Docker or JVM; standard profile on **Kafka, PostgreSQL, S3 (SeaweedFS) and Debezium CDC** via Docker Compose; container image; Kubernetes manifests |
| Interfaces | FastAPI control plane with role-based keys and rate limiting; React dashboard |

## Results

Fifteen rounds of fault campaigns have been scored. Each round froze its configuration before
scoring its held-out campaigns.

The round-15 baseline was tested on 35 tuning faults and 77 held-out faults in two
campaigns. Of the held-out faults, 42 overlap with another fault.

Primary grouping now suppresses waits explained by an earlier-finishing slow task. On round 17's
fresh low-traffic campaigns, false incidents fell from five to four and detected faults stayed at
26 of 30. See the [round-17 results](docs/benchmarks/RESULTS.md#round-17).

Round 18 re-ranks places 2 and 3 when a failed task is the top suspect, so a second fault in the
same incident is not crowded out: top-3 root cause on its fresh pair rose from 0.933 to 0.973.

Held-out results (round 18, 79 faults):

| | Target | Held-out | |
|---|---|---|---|
| Detection recall | ≥ 0.90 | 0.949 (75 of 79; round 15's pair 1.00) | met |
| Alert precision | ≥ 0.85 | 0.905 (0.22 false incidents per day) | met |
| Top-3 root cause | ≥ 0.90 | 0.973 (1.00 single faults, 0.955 overlapping; round 17 on the same faults 0.933) | met |
| Recovery decision valid | above "always escalate" | 0.911 (72 of 79), against 0.734 (58 of 79) | met |
| Unwarranted recovery proposals (composite scoring) | at most round 17's on the same faults (0) | 0 | met |
| LLM diagnosis (Gemma 4 12B, local, round 4) | — | top-1 0.42–0.52 vs 0.48 for the evidence ranker; top-3 0.52 vs 0.79 | no gain |
| LLM recovery planner (round 4) | — | 0.77, with 3 unwarranted changes (rule planner 0.80, 0) | worse than the rule planner |
| Standard profile (Kafka, PostgreSQL, S3) | — | gold tables identical to the development profile; CDC replays to the source state | verified |

A stress suite also runs the frozen system under 12 operating conditions: traffic levels, declared
and undeclared sales peaks, growth, noisy lateness, overlap, fault length and spacing, and short
calibration. Over 229 faults (round-9 system) recall is 0.97, top-3 0.94 and the planner 0.86
against 0.70 for always escalating; undeclared sales peaks drop alert precision to 0.38.

Negative results are reported alongside the positive ones:

- **Every result comes from a simulated enterprise.** Faults are injected into synthetic data
  with known ground truth; no real company's data or incidents have been run through the system.
- On the round-18 held-out pair, the two adopted planner changes altered no decision; one of them
  has now had no effect on three fresh sets. Late-arriving data is the weakest fault kind (3 of 7
  correct on that pair).
- On the round-15 held-out pair, top-3 ranking and recovery scores tied the round-14 baseline.
  False incidents dropped from 30 to 26. The planner recorded one unwarranted proposal under
  composite scoring and five under strict scoring. The evaluation scored proposed plans offline.
- Alert precision on the round-10 held-out pair was 0.846, under the 0.85 target. Round 11's step
  floor lifts it to 0.920 on its own held-out pair (round-10 system 0.897), at the cost of one
  fault out of the top 3 and one planner decision. Round 12's orphan-rule inhibition removed 128
  alerts in development but only 5 on its held-out pair, 2 of them true. Round 13's late-arrival
  change gained 4 planner decisions out of 961 in development and none on its held-out pair.
- Round 10's planner gains one decision out of 75, and only under a scoring change that credits a
  plan for escalating what its repair does not cover; scored the old way it ties round 9. Round 9
  added one fault to the top 3 out of 72. Gains this small are within the noise of one held-out set.
- The same rule planner scored 0.89 on round 8's held-out faults and 0.80 on round 9's.
- Undeclared sales peaks drop alert precision to 0.38. Round 8 lets operators declare them (0.74).
- Top-3 was below 0.90 on the round-8 tuning campaign (0.83), on `heldout9b` alone (0.89) and in
  the first stress run (0.86), so the held-out 0.96 is not a guarantee.
- In round 3 the rule planner lost to always escalating; it needed a fourth campaign pair to pass.
- None of the research methods (MLP detector, learned ranker, causal discovery) is a significant
  improvement.

Full results, per-kind tables, earlier rounds and threats to validity are in
[docs/benchmarks/RESULTS.md](docs/benchmarks/RESULTS.md). Every configuration tried is in
[docs/research/TRIALS.md](docs/research/TRIALS.md), and raw JSON is in `docs/benchmarks/results/`.

## Quick start

Development profile requirements: Python 3.12+, Node 20+ (dashboard only). No Docker, JVM or cloud
account. The standard profile below needs Docker.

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

Add `--online-recovery` to a campaign to record proposals in `recovery-plans.jsonl` inside its
data directory. At each simulated hour after warm-up, the detector and rule planner use the
observations available at that hour. Each record contains the proposed plan and simulated timestamp
when an incident first opens. The campaign continues without executing the proposals. The flag is
off by default.

### Standard profile (Docker)

The same platform on Kafka, PostgreSQL, S3-compatible storage (SeaweedFS) and Debezium:

```bash
pip install -e ".[dev,api,standard]"
docker compose -f deploy/compose/docker-compose.yml up -d --wait
docker compose -f deploy/compose/docker-compose.yml run --rm s3-init    # create the warehouse bucket

# Contract, reproducibility and live CDC tests against the stack
export DS_TEST_KAFKA=localhost:9092 DS_TEST_CONNECT=http://localhost:8083 \
  DS_TEST_PG=postgresql+psycopg://datasentinel:datasentinel-dev@localhost:55432 DS_TEST_S3=http://localhost:9000
pytest tests/unit/eventlog tests/integration/test_standard_profile.py tests/integration/test_cdc_debezium.py

# Container image, and Kubernetes manifests (fill in deploy/k8s/secrets.env first)
docker build -t datasentinel:0.1.0 .
cp deploy/k8s/secrets.env.example deploy/k8s/secrets.env
# Docker Desktop's kind-mode cluster cannot see local images: load the image into its node once
docker save datasentinel:0.1.0 | docker exec -i desktop-control-plane ctr -n k8s.io images import -
kubectl apply -k deploy/k8s
kubectl -n datasentinel wait --for=condition=complete job/datasentinel-simulate --timeout=900s
kubectl -n datasentinel wait --for=condition=complete job/datasentinel-cdc --timeout=900s
```

On Docker Desktop's Kubernetes, a fresh `apply` starts every pod with no restarts. The one-day
simulation Job then produces the same event counts as the Compose run.

The CDC Job waits for Kafka Connect, registers the `datasentinel-customers` connector, and waits
for it to run. Debezium publishes `shop.public.customers` changes to `cdc.public.customers`.
The connector configuration contains a reference to `DS_PG_PASSWORD`, which Connect resolves
from its Kubernetes Secret. The registration Job never receives the password.

To register again or target another Connect worker, port-forward the service and run the CLI:

```bash
kubectl -n datasentinel port-forward service/connect 8083:8083
# In a second terminal
DS_CDC_CONNECT_URL=http://127.0.0.1:8083 datasentinel cdc
```

Override `DS_CDC_CONNECTOR_NAME`, `DS_CDC_DATABASE`, `DS_CDC_HOST`, `DS_CDC_PORT`, `DS_CDC_USER`,
`DS_CDC_TABLES` (comma-separated), `DS_CDC_SLOT`, `DS_CDC_TOPIC_PREFIX`, or `DS_CDC_WAIT_SECONDS`
as needed. Database host and port are resolved by the Connect worker. Keep the slot and topic prefix
stable across restarts. Running the command again leaves an identical connector configuration in place.

The Compose credentials are local development defaults; override them with `DS_PG_PASSWORD` and
`DS_S3_SECRET`.

## Design in one page

- **Ports and adapters.** Every infrastructure service sits behind an interface with two real
  implementations.
  - The development profile needs no Docker or JVM: a SQLite event log with offsets, consumer
    groups, replay and DLQ; an Iceberg catalogue on SQLite; local files; DuckDB; an in-process
    orchestrator.
  - The standard profile swaps in Kafka, PostgreSQL and S3, and adds Debezium change data capture.
  - A seeded run produces identical gold tables on both.

  Spark, Airflow, Trino and Neo4j are not used. ([ADR-0001](docs/decisions/0001-native-development-profile.md))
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
  agents/ recovery/                                            LLM diagnosis and planning; policy, sandbox, executor
  mlops/                                                       model registry, experiment tracking, drift
  simulation/ evaluation/                                      enterprise, chaos, ground truth; scoring
  api/ cli/                                                    FastAPI control plane; command line
dashboard/                                                     React + TypeScript dashboard
deploy/compose/ deploy/k8s/ Dockerfile                         standard profile: Compose stack, Kubernetes, image
docs/                                                          architecture, ADRs, threat model, results, trial log
benchmarks/                                                    throughput benchmark
tests/                                                         unit, integration, property, architecture
```

## Limitations

See [docs/PROJECT_STATUS.md](docs/PROJECT_STATUS.md) for the full list. The most important: all
results come from a synthetic enterprise whose faults were designed by the same author as the
detectors and root-cause heuristics, so they measure the platform against known failure modes, not
against the open world. Further candidate changes need fresh held-out campaigns. The standard
profile is single-node, locally and in Kubernetes. The Kubernetes
deployment has been tested on a one-node Docker Desktop cluster only.

## Licence

MIT, see [LICENSE](LICENSE).
