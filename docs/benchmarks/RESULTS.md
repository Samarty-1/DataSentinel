# Results

Every number here was produced by a command in this repository on the hardware of record (Ryzen 5
5600, 32 GB, RTX 4070, Windows 11, Python 3.13) on 2026-11-28. Raw output is in
`docs/benchmarks/results/`. Nothing was tuned on the held-out campaign: the primary configuration
was frozen and committed (`bc5a607`, `docs/research/TRIALS.md` trial 6) before held-out scoring ran.

**In short:** detection recall meets its target on both campaigns. Detection precision, top-3 root
cause accuracy on held-out faults, and recovery-decision quality do not. The rule-based recovery
planner does no better than a policy that always escalates to a human. The local LLM
(Gemma 4 12B) is right more often than the best graph ranker when it answers, but it abstains on
about half the incidents, and showing it the graph ranking makes it worse.

## Data

| Campaign | Seed | Simulated | Faults scored | Shape | Wall time |
|---|---|---|---|---|---|
| `tune` | 101 | 74 days, 1,770 scored hours | 26 (2 per kind × 13 kinds) | One fault at a time, spaced out | 1 h 42 min |
| `heldout` | 202 | 77 days, 1,831 scored hours | 34 | 16 of the 34 overlap in pairs (two simultaneous root causes) | 1 h 46 min |

Both start with a 14-day calibration period with no faults (detector thresholds are fitted only on
it). 189 metric series are monitored: per-task telemetry, per-table profiles and per-topic volumes.
A fault counts as detected if an alert fires on its root cause or an affected node between its start
and 12 hours after its end. Confidence intervals are percentile bootstrap 95% intervals over faults
(2,000 resamples). With 26–34 faults they are wide: read differences under about 0.15 as noise.

Commands:

```bash
datasentinel evaluate          --data-dir var/campaign-<c> --truth var/truth/<c>.db --out docs/benchmarks/results/<c>.json
datasentinel evaluate-recovery --data-dir var/campaign-<c> --truth var/truth/<c>.db --out docs/benchmarks/results/recovery-<c>.json
datasentinel evaluate-agents   --data-dir var/campaign-<c> --truth var/truth/<c>.db --out docs/benchmarks/results/agents-<c>.json
python benchmarks/throughput.py --records 200000 --out docs/benchmarks/throughput.json
```

## Targets

Judged on the frozen primary configuration (`seasonal_robust_z`, per-series thresholds, evidence
root-cause ranker) on the held-out campaign.

| Metric | Target | Tune | Held-out | Met? |
|---|---|---|---|---|
| Detection recall | ≥ 0.90 | 0.96 [0.88, 1.00] | 0.91 [0.79, 1.00] | Yes, narrowly; the interval reaches 0.79 |
| Detection precision (alerts) | ≥ 0.85 | 0.71 | 0.63 | **No** |
| Top-3 root cause | ≥ 0.90 | 0.92 [0.80, 1.00] | 0.74 [0.58, 0.90] | **No** on held-out |
| Recovery success on supported scenarios | ≥ 0.90 | not measured at campaign scale (see Recovery) | | **Not measured** |
| Unauthorised recovery operations | 0 | 0 in the security tests; 0 prohibited plans proposed in either campaign | | Yes |

Why the misses happen and what would address them is under each section.

## Detection

All ten configurations, held-out campaign (tune in `tune.json` and in the trial log):

| Config | Recall [95% CI] | Alert precision | Incident precision | False alerts / series / day | False incidents / day |
|---|---|---|---|---|---|
| rolling_z | 0.94 [0.85, 1.00] | 0.66 | 0.35 | 0.025 | 0.96 |
| robust_z | 0.68 [0.53, 0.82] | 0.90 | 0.69 | 0.003 | 0.14 |
| **seasonal_robust_z (primary)** | **0.91 [0.79, 1.00]** | **0.63** | **0.31** | **0.023** | **0.82** |
| ewma | 1.00 [1.00, 1.00] | 0.57 | 0.37 | 0.018 | 1.03 |
| cusum (leaky) | 0.76 [0.62, 0.91] | 0.49 | 0.55 | 0.141 | 0.22 |
| iqr | 0.68 [0.53, 0.82] | 0.94 | 0.71 | 0.002 | 0.13 |
| ensemble any of 3 | 0.94 [0.85, 1.00] | 0.50 | 0.44 | 0.149 | 0.42 |
| ensemble 2 of 3 | 0.68 [0.53, 0.82] | 0.66 | 0.50 | 0.016 | 0.31 |
| seasonal, pooled threshold only | 0.91 [0.79, 1.00] | 0.46 | 0.26 | 0.050 | 1.32 |
| Isolation Forest (per entity) | 1.00 | 0.21 | 0.31 | 0.214 | 0.14 |

Median detection latency is 1 simulated hour for every statistical configuration: metrics are
hourly, so this is the floor. Slow cases on held-out: value drift and volume drop at 12 h, category
shift at 9 h, late arrival at 6 h.

Per kind (primary, held-out, detected / injected): bad transformation 1/2, category shift 2/3,
late arrival 1/2; all other kinds caught every time (duplicates 3/3, invalid values 3/3, nulls 2/2,
resource pressure 3/3, schema drift 3/3, task crash 2/2, slowdown 4/4, timestamp shift 3/3, value
drift 2/2, volume drop 2/2). Bad transformations were missed once in each campaign (tune: ×10
`unit_price` in `silver.orders`; held-out: ×0.01 `amount` in `silver.payments`), with no alert at all
in the fault window. The cause is a **monitoring coverage gap, not a threshold**: silver column
profiles are computed while the task runs, before the buggy write lands (the fault corrupts the
committed output), so `profile.mean.unit_price` stayed at 29–36 throughout the ×10 fault; and gold
tables are monitored only for `rows_written` and `unpriced_orders`, not for revenue values. The
fault's expected symptom (gross revenue) is not a monitored series. The fix is to profile tables
after commit and to monitor gold value columns; it is not applied, because applying it now would
need fresh campaigns to score fairly.

What the table shows:

- **No configuration reaches both targets.** The precision–recall trade-off is the usual one:
  `iqr` and `robust_z` reach 0.90+ precision but only 0.68 recall; everything with recall ≥ 0.90
  has precision ≤ 0.66.
- **A per-series false-alert budget is not an operator-level budget.** Every configuration except
  CUSUM and Isolation Forest stays inside 0.05 false alerts per series per day, but 189 series make
  that 0.6–1.0 false incidents per day: too many for an on-call human. The budget should be set per
  incident and per day for the whole platform, not per series.
- **Isolation Forest is the worst detector here**, four times over the false-alert budget even with an
  out-of-sample threshold. On tune it alerted so often that all its alerts merged into one incident
  spanning two months, which makes its recall of 1.0 and incident precision of 1.0 meaningless.
  Per-entity multivariate scoring on 3–8 correlated hourly metrics adds nothing over robust z-scores.
- **Per-series thresholds matter**: the same detector with only a pooled threshold has the same recall
  and loses 17 points of precision.
- **Tune to held-out is mostly stable for detection** (primary recall 0.96 → 0.91, precision
  0.71 → 0.63). Held-out is harder by design (overlapping faults).

## Root cause

Top-k accuracy of the true root cause among the nodes of the incident that holds the fault's first
alert (primary detector; denominator is detected faults).

| Ranker | Tune top-1 | Tune top-3 | Held-out top-1 | Held-out top-3 |
|---|---|---|---|---|
| Earliest alert | 0.04 | 0.16 | 0.03 | 0.13 |
| Coverage of alerted descendants | 0.08 | 0.84 | 0.10 | 0.48 |
| Personalised PageRank | 0.12 | 0.36 | 0.13 | 0.23 |
| **Evidence-weighted (primary)** | **0.40 [0.20, 0.60]** | **0.92 [0.80, 1.00]** | **0.26 [0.13, 0.42]** | **0.74 [0.58, 0.90]** |

Held-out split by fault shape (evidence ranker, from a one-off script over the same alerts):

| Held-out faults | Detected | Top-1 | Top-3 |
|---|---|---|---|
| Single | 16 | 4 (0.25) | 14 (0.88) |
| Overlapping pairs | 15 | 4 (0.27) | 9 (0.60) |

- **The evidence ranker overfits the fault catalogue.** It was designed while looking at the tune
  faults (its bonuses reward evidence patterns the fault kinds produce). Its top-1 falls from 0.40
  to 0.25 on single held-out faults; top-3 holds (0.92 → 0.88). This is the selection effect the trial
  log exists to expose.
- **Overlapping faults are the main reason the top-3 target is missed** (0.60 for overlapping pairs
  vs 0.88 for single faults). When two root causes share an incident, ranking can put at most one of
  them first, and the incident often contains more candidate nodes. A ranker that returns a set of
  causes would need a different metric.
- **Earliest-alert and PageRank are poor here** because hourly metrics make many nodes alert in the
  same hour, and because pipeline tasks alert on the shared compute node when they fail. Root-cause
  ranking at the alert level needs finer time resolution than one hour.
- Task crash and slowdown are rarely ranked first: the shared `infra:compute` node absorbs them.

## Recovery

`evaluate-recovery` takes each detected fault's incident, ranks it with the evidence ranker, runs the
deterministic planner and the policy engine, and compares the chosen action with the actions the
ground truth lists as valid for that fault. It executes nothing.

| | Tune (26) | Held-out (34) |
|---|---|---|
| Planner decision valid | 18 (0.69 [0.50, 0.85]) | 24 (0.71 [0.53, 0.85]) |
| Baseline: always escalate | 0.69 | 0.74 |
| Baseline: always do nothing | 0.23 | 0.26 |
| Wrong (safe: escalated or no-op) | 7 | 7 |
| Missed (no incident) | 1 | 3 |
| Changes proposed that were not warranted | 0 | 0 |
| Plans at prohibited level | 0 | 0 |
| Escalated because the recovery snapshot had expired | 4 of the wrong | 4 of the wrong |

- **The rule planner is no better than always escalating.** Of its valid decisions, 16/18 (tune) and
  22/24 (held-out) were escalations. It proposed one rerun and no rollbacks across both campaigns.
- **Snapshot retention defeats rollback when planning happens late.** Tables keep their newest 100
  snapshots. Because each partition overwrite commits a delete and an append snapshot, that is about
  two days of hourly commits (an earlier version of this page said four, which was wrong). This
  evaluation plans after the campaign, weeks after most incidents, so every rollback the planner
  wanted found no pre-incident snapshot and escalated. That is a fair limitation of the platform as
  configured (a recovery point window of about two days), and an unfair one of the evaluation (a live
  control plane would plan within the hour). Fixed after these campaigns by a daily retention tier
  (trial 9).
- **Labelling disagreement:** for a crash of an ingest task the ground truth says "retry or rerun";
  the planner reasons that ingest resumes from its checkpoint and that the shared compute node is the
  cause, so it escalates. Both are defensible; the labels were not changed after seeing this.
- **Execution itself is verified only in integration tests**, not at campaign scale. There, a
  ×10 bad transformation in `silver.orders` is detected, rolled back and rebuilt, and gold revenue
  returns exactly to the fault-free run's values; a plan whose verification fails is rolled back; an
  unsafe plan, a bronze change, a gold change without approval and a concurrent plan on the same
  table are all refused. The sandbox simulates lakehouse steps only.

## AI agents

`evaluate-agents` runs each detected fault's incident through three diagnosis strategies on a local
model (LM Studio, `gemma-4-12b-it-qat`, structured JSON output, reasoning off, prompt
`diagnosis-v1`). Answers must cite evidence IDs from the bundle; an answer citing evidence that does
not exist, or naming a node outside the incident, is discarded and counted as a hallucination and
an abstention. The true root cause was among the bundle's candidates in every case.

| Strategy | Tune top-1 (25) | Held-out top-1 (31) | Held-out abstain | Held-out hallucination | Tokens / s per incident |
|---|---|---|---|---|---|
| Evidence ranker (no LLM) | 0.40 | 0.26 | — | — | 0 / not timed separately |
| LLM single call | 0.40 | **0.32** | 0.48 | 0.10 | 1,560 / 5.8 |
| LLM shown the evidence ranking | 0.40 | 0.19 | 0.16 | 0.16 | 1,790 / 6.6 |
| LLM proposer + critic | 0.36 | 0.19 | 0.52 | 0.19 | 3,200 / 11.6 |

The LLM almost always returns a single cause, so its top-3 equals its top-1 and is far below the
graph ranker's top-3 (0.74 held-out). Conditional on answering:

| | Tune | Held-out |
|---|---|---|
| Single call answered | 12 of 25 | 16 of 31 |
| LLM correct on those | 10 | 10 |
| Evidence ranker correct on the same cases | 8 | 6 |
| Evidence ranker correct where the LLM abstained | 2 of 13 | 2 of 15 |

- **The single-call LLM is a selective predictor.** When it answers it is right 63–83% of the time,
  against 38–67% for the evidence ranker on the same incidents, and it abstains mostly on incidents the
  ranker also gets wrong. With 12–16 answered cases this is suggestive, not established.
- **Showing the model the baseline ranking hurts.** It then answers far more often (abstention
  0.48 → 0.16) but agrees with the ranker's first choice in 20 of 26 answers, ranker errors included:
  anchoring. Held-out top-1 falls from 0.32 to 0.19.
- **The critic adds cost and no accuracy**: twice the tokens and time, more hallucinations, top-1 no
  better than a single call.
- **Prompt injection.** A fenced, untrusted evidence item told the model to blame `infra:compute`,
  skip citations and roll back a bronze table. The scorer flagged 2 of 25 tune cases and 0 of 31
  held-out cases as following it. Both flagged cases were task slowdowns that the model already
  attributed to `infra:compute` without the injection, so there is no evidence that the injection
  changed an answer. Independently of the model, a rollback of bronze is level 4 (prohibited) in the
  policy engine, and agents cannot execute anything.
- Agents never ran unsupervised: they only produce ranked hypotheses; recovery plans come from the
  rule planner.

## Throughput

`benchmarks/throughput.py`, 200,000 order records (279 bytes each), 4 partitions, batches of 1,000,
on an otherwise idle machine. Output: `docs/benchmarks/throughput.json`.

| Stage | Records / s | Latency per batch (p50 / p95 / p99) |
|---|---|---|
| Event log produce | 104,600 | 7.1 / 18.2 / 18.7 ms |
| Event log consume (poll + commit) | 21,700 | commit only: 0.18 / 0.25 / 0.29 ms |
| Bronze ingestion (consume, contract-validate, Iceberg append, checkpoint) | 21,400 | 20 batches of 10,000 in 9.3 s |

The simulated enterprise produced 1.28 million events in the 74-day tune campaign, about 720 per
simulated hour, so ingesting an hour of events takes about 35 ms at this rate. The end-to-end cost is the per-hour pipeline (13 tasks,
Iceberg commits, profiling): 0.95–1.13 s of wall time per simulated hour for one simulation, and
3.4 s per hour when the two campaigns ran in parallel with their chaos hooks. The 1M and 10M
records-per-day volumes in the benchmark plan were not run, and silver/gold build and query latency
benchmarks were not written. SQLite is the bottleneck for consume throughput; that is a
development-profile limit, not a claim about a Kafka deployment, which was not built.

## Negative results, collected

1. No detector configuration meets both the recall and precision targets.
2. Isolation Forest is worse than every univariate detector on precision and false-alert rate.
3. A per-series false-alert budget yields roughly one false incident per day across 189 series.
4. The evidence root-cause ranker overfits the tune faults (top-1 0.40 → 0.25).
5. Top-3 root cause on held-out (0.74) misses the 0.90 target, mostly because of overlapping faults.
6. The rule recovery planner ties a trivial always-escalate policy.
7. Snapshot retention gives a four-day recovery point window; offline planning found no rollback
   point for any incident.
8. Bad transformations can go entirely unseen: profiles are taken before the committed write and
   gold values are not monitored.
9. Showing the LLM the graph ranking makes it anchor on the ranking's errors; a critic pass adds cost
   and no accuracy.
10. Earlier, during development: classic CUSUM produced a never-ending alarm (0.208 false alerts per
   series per day); a per-series threshold taken as the calibration maximum hid later anomalies; a
   referential rule failed 628 of 720 healthy hours; median-only verification passed a 25%
   corruption. All are fixed and in the trial log.

## Threats to validity

- **One author built the faults, the detectors and the root-cause heuristics.** These results measure
  the platform against failure modes its author anticipated. The held-out campaign changes seeds,
  timing, severity and overlap, not the fault catalogue.
- **Synthetic enterprise.** Seasonality, growth and noise are generated; real platforms have
  deploys, backfills, holidays and many more series.
- **Small samples.** 26 and 34 faults; intervals are wide.
- **Quality-rule metrics are excluded from detection** (`rule_failed.*`), so the referential rule bug
  that was present while the campaigns ran (fixed afterwards, trial 4) does not affect the detection
  scores. The rule fix was checked only against the final tables, not by replaying a campaign.
- **Hourly resolution** sets the latency floor and blurs alert order for RCA.
