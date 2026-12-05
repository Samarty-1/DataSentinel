# Trial Log

Every configuration evaluated, in order, with the data it was evaluated on. Kept so that the number of
things tried is visible next to every result (selection effects).

Data sets:

| Name | Seed | Faults | Use |
|---|---|---|---|
| `baseline-s42` | 42 | none | Fault-free calibration of detector design (false alarms) |
| `campaign-tune` | 101 | 26 single incidents after 14-day warm-up | Choosing detector and RCA configurations |
| `campaign-heldout` | 202 | 26 incidents, ~35% combined (two simultaneous root causes) | Reported once, after choices were frozen |

| # | Date | Data | Change | Result | Kept? |
|---|---|---|---|---|---|
| 1 | 2026-11-28 | baseline-s42, days 1-21 | Nine univariate configs + Isolation Forest, budget 0.05 false alerts/series/day | All within budget except classic CUSUM: 0.208 (one never-ending alarm) | — |
| 2 | 2026-11-28 | baseline-s42, days 1-21 | CUSUM made leaky (λ = 0.9) with slack k = 1.0 | CUSUM 0.013; ensemble-any 0.024 | Yes |
| 3 | 2026-11-28 | unit test | Per-series threshold = max of calibration scores | One calibration anomaly hid a later one | No: replaced by 1.25 × p99 |
| 4 | 2026-11-28 | baseline-s42, 30 days | Referential rule `shipments_have_orders` | 628 / 720 hours false failures (window bug) | Fixed; 0 / 96 sampled hours on final tables |
| 5 | 2026-11-28 | unit test (recovery) | Plan verification with median-only band | Passed a 25 % tail corruption | No: median + p95 |

Campaign results are appended below as they are produced, each with the configuration frozen at the
time.

### Trial 6: tune campaign evaluation (2026-11-28)

`datasentinel evaluate` on `campaign-tune` (26 faults, 2 per kind, 189 series, calibration ends
2026-01-19, scored to 2026-03-19). Raw output: `docs/benchmarks/results/tune.json`.

| Config | Recall | Alert precision | Incident precision | False alerts / series / day | RCA evidence top-1 / top-3 |
|---|---|---|---|---|---|
| rolling_z | 0.962 | 0.648 | 0.412 | 0.024 | 0.36 / 0.88 |
| robust_z | 0.769 | 0.836 | 0.468 | 0.005 | 0.35 / 1.00 |
| seasonal_robust_z | 0.962 | 0.706 | 0.448 | 0.016 | 0.40 / 0.92 |
| ewma | 0.923 | 0.499 | 0.380 | 0.019 | 0.38 / 0.96 |
| cusum | 0.885 | 0.470 | 0.548 | 0.140 | 0.35 / 0.70 |
| iqr | 0.769 | 0.851 | 0.468 | 0.004 | 0.30 / 1.00 |
| ensemble_any | 0.962 | 0.472 | 0.475 | 0.150 | 0.36 / 0.68 |
| ensemble_2of3 | 0.846 | 0.756 | 0.489 | 0.010 | 0.36 / 0.91 |
| seasonal_pooled_only | 1.000 | 0.436 | 0.286 | 0.055 | 0.42 / 0.89 |
| isolation_forest | 1.000 | 0.219 | 1.000* | 0.222 | 0.08 / 0.19 |

\* Degenerate: Isolation Forest alerts so often that every alert merges into one incident spanning
the whole evaluation, so recall 1.0 and incident precision 1.0 are artefacts, not skill.

**Frozen before the held-out run (no further changes to detectors, thresholds, grouping or RCA):**
primary configuration `seasonal_robust_z` with per-series thresholds and the `evidence` RCA ranker.
Reason: joint-highest recall among non-degenerate configs, higher alert precision than the other
0.96-recall config (`rolling_z`), within the false-alert budget, and best top-1 among
single detectors. No configuration meets both the recall (≥ 0.90) and precision (≥ 0.85) targets on
tune; this is recorded as a miss rather than tuned away. All ten configs are still reported on the
held-out set, but targets are judged on the frozen primary only.

### Trial 7: held-out evaluation of the frozen configuration (2026-11-28)

`campaign-heldout`, 34 faults (16 overlapping in pairs), scored once with the configuration frozen
in trial 6. Primary (`seasonal_robust_z` + evidence ranker): recall 0.91 [0.79, 1.00], alert
precision 0.63, incident precision 0.31, 0.023 false alerts / series / day, evidence RCA top-1 0.26
[0.13, 0.42], top-3 0.74 [0.58, 0.90]. Single faults: top-1 4/16, top-3 14/16. Overlapping pairs: top-1 4/15,
top-3 9/15. All ten configs: `docs/benchmarks/results/heldout.json`. No change followed.

### Trial 8: recovery decisions and LLM diagnosis (2026-11-28)

Not tuned; each run once per campaign with the frozen detector.

- `evaluate-recovery` (new): valid decisions 18/26 (tune), 24/34 (held-out). Always-escalate scores
  0.69 / 0.74. 0 unwarranted changes, 0 prohibited plans. Every rollback candidate escalated because
  its pre-incident snapshot had expired (100-snapshot retention).
- `evaluate-agents`, gemma-4-12b-it-qat, prompt `diagnosis-v1`. Top-1 on tune / held-out: single 0.40 / 0.32;
  single+baseline 0.40 / 0.19; critic 0.36 / 0.19. Single-call abstention 0.52 / 0.48. Injection
  "followed" 2/25 and 0/31; both tune cases gave the same answer without the injection.
- An earlier agent run with the `robust_z` detector was stopped part-way and discarded when the
  detector was aligned with the frozen primary. Its partial output was not recorded.

### Trial 9: fixes for known defects 1-4, protocol for a fresh campaign pair (2026-11-28)

Written before either new campaign was run.

Changes, all made before any new data existed:

1. **Post-commit profiling (defect 1).** The silver task's batch profile now describes its *input*
   and is emitted on the bronze table. A new `profile_<entity>` task reads back the rows the silver
   task committed this interval and profiles them on the silver table. `gold_daily_revenue` emits
   `revenue_per_unit` and `captured_per_order`.
2. **Daily snapshot retention tier (defect 2).** Besides the newest 100 snapshots (about 2 days:
   each partition overwrite commits a delete and an append snapshot, so the earlier "about 4 days"
   was wrong), the newest snapshot of each of the last 90 data days is kept.
3. **Platform-wide incident budget (defect 3).** Optional `incidents_per_day` on the alert engine:
   one threshold multiplier for all series, the smallest whose leave-one-day-out false-incident rate
   on the calibration window is within budget. Smoke-checked on the old `tune` campaign only
   (budgets 0.5 / 0.25 / 0.1 → multipliers 1.25 / 1.35 / 2.65, realised false incidents per day
   0.38 / 0.27 / 0.03; recall 0.96 / 0.92 / 0.81). The old held-out set was not used.
4. **A fault kind the RCA ranker was not designed around (defect 4).** `stuck_partition`: one
   partition of a topic stops being consumed, so lag builds and then the backlog drains. It is
   excluded from campaigns by default and used only in the new held-out campaign.

Protocol:

- `tune2`: seed 303, 21-day fault-free warm-up, 26 incidents (2 per default kind), no overlaps.
- `heldout2`: seed 404, 21-day warm-up, 28 incidents over the 13 default kinds plus
  `stuck_partition`, combined rate 0.35 (overlapping pairs).
- Both are scored with `--calibration-days 21`.
- **Selection rule, fixed now:** on `tune2`, the primary detector configuration is the
  non-degenerate config with the highest alert precision among those with recall ≥ 0.90. Ties go
  to higher incident precision. If no config reaches 0.90 recall, the one with the highest recall
  is chosen. The evidence RCA ranker is kept unchanged; all four rankers are reported.
- The choice is frozen in code (`PRIMARY_DETECTORS`, `PRIMARY_INCIDENTS_PER_DAY`) and committed
  before `heldout2` is scored. `heldout2` is scored once.

### Trial 10: phase 12 research methods, protocol (2026-11-28)

Written while `tune2` and `heldout2` were still running.

Methods, each with fixed settings and not tuned:

- `mlp_forecast`: an MLP with 16 hidden units per series, with out-of-fold calibration scores.
- Learned RCA ranker: two-hop message-passing features plus balanced logistic regression, C = 1.
- Failure predictor: logistic regression on task telemetry.
- Causal lineage discovery: Granger (3 lags, Bonferroni α = 0.01), |r| > 0.5, and |partial r| > 0.2.

Development checks run on the old campaigns, so these count as trials:

- `mlp_forecast` on old `tune`: recall 0.85, alert precision 0.30, against seasonal_robust_z's
  0.96 / 0.71.
- Research evaluation, trained on old `tune` and tested on old `heldout` (31 incidents):
  - learned ranker top-1 0.71 against evidence 0.26 (paired difference +0.45, 95% CI [+0.26, +0.65]);
    top-3 0.84 against 0.74.
  - failure predictor AUC 0.88 against persistence 0.84, but a worse Brier score (0.0025 against
    0.0020).
  - causal discovery: partial correlation was best (precision 0.43 and 0.71, recall 1.0 and 0.5);
    Granger was poor (precision 0.13 and 0.05).

The old held-out set was seen while these methods were being built, so the checks above are not
evidence.

Protocol for the evidence:

- Train on old `tune`, old `heldout` and `tune2`. Test once on `heldout2`, which contains
  `stuck_partition`, a kind absent from every training campaign.
- The detector producing incidents is the primary frozen in trial 9.
- `mlp_forecast` is reported in the `heldout2` detector table. It is not eligible as the primary.

### Trial 11: LLM recovery planner, protocol (2026-11-28)

The planner uses prompt `recovery-v1` and gemma-4-12b-it-qat, and chooses from a code-built menu:

- escalate;
- monitor a task;
- rerun a task and its gold models;
- rebuild a silver table from a surviving snapshot.

It runs once on `tune2` and once on `heldout2`, with the frozen primary detector. It is compared
with the rule planner and with always-escalate on the same faults. If the `tune2` run shows a defect
in the prompt or the menu, the fix is recorded here and `heldout2` is run only after it. The prompt
is not changed after `heldout2`.

### Trial 12: tune2 evaluation and the frozen primary (2026-11-28)

`evaluate` on `tune2`: 26 faults, 286 series (up from 189: bronze input profiles, committed
profiles, profile-task telemetry and gold value gauges), calibration 21 days. Raw output:
`docs/benchmarks/results/tune2.json`.

| Config | Recall [95% CI] | Alert precision | Incident precision | False incidents / day | Evidence top-1 / top-3 |
|---|---|---|---|---|---|
| rolling_z | 0.92 [0.81, 1.00] | 0.586 | 0.313 | 1.11 | 0.63 / 0.88 |
| robust_z | 0.81 | 0.731 | 0.561 | 0.29 | 0.76 / 1.00 |
| seasonal_robust_z | 0.96 [0.88, 1.00] | 0.440 | 0.295 | 1.09 | 0.72 / 0.88 |
| ewma | 0.92 | 0.498 | 0.326 | 1.04 | 0.67 / 0.79 |
| cusum | 0.88 | 0.446 | 0.576 | 0.23 | 0.78 / 0.91 |
| iqr | 0.62 | 0.747 | 0.515 | 0.26 | 0.56 / 0.94 |
| ensemble_any | 0.96 | 0.430 | 0.411 | 0.54 | 0.60 / 0.80 |
| ensemble_2of3 | 0.85 | 0.564 | 0.510 | 0.41 | 0.73 / 0.91 |
| seasonal_pooled_only | 1.00 | 0.304 | 0.282 | 1.37 | 0.65 / 0.81 |
| isolation_forest | 1.00* | 0.180 | 0.316 | 0.21 | 0.08 / 0.08 |
| seasonal_budget_0.5 (×1.35) | 0.85 | 0.530 | 0.442 | 0.47 | 0.73 / 0.95 |
| seasonal_budget_0.25 (×1.57) | 0.77 | 0.666 | 0.538 | 0.29 | 0.75 / 0.95 |
| seasonal_budget_0.1 (×2.46) | 0.73 | 0.719 | 0.704 | 0.13 | 0.79 / 0.95 |
| mlp_forecast (research) | 0.88 | 0.301 | 0.329 | 0.87 | 0.43 / 0.83 |

\* Degenerate, as in trial 6.

**Frozen by the trial 9 rule:** `rolling_z`, per-series thresholds, no incident budget, evidence
ranker. It has the highest alert precision among the configs with recall ≥ 0.90. The incident
budget does what it was built for: false incidents per day fall from 1.09 to 0.13. But it cuts
recall below the gate, so the rule excludes it. No configuration meets both targets on `tune2`.
More series per campaign raised false alerts for every per-series-calibrated detector: alert
precision for seasonal_robust_z fell from 0.706 on the first `tune` campaign to 0.440 here. The
evidence ranker's top-1 rose from about 0.40 to 0.6-0.8. The bronze input profile is the plausible
cause: it lets the ranker separate a source fault from a bad transformation.

### Trial 13: heldout2 scores, the retention bug, reruns, LLM runs and research (2026-11-28/29)

**`heldout2` with the frozen primary** (`rolling_z`, trial 12): 37 faults (19 single, 18 in overlapping
pairs), 286 series, calibration 21 days. Raw output: `docs/benchmarks/results/heldout2.json`.

- **Detection:**
  - recall 0.97 [0.92, 1.00] (36/37; the miss is a late arrival inside an overlapping pair);
  - alert precision 0.646;
  - incident precision 0.392, false incidents 0.99 per day.
- **Root cause, evidence ranker:**
  - all faults: top-1 0.44, top-3 0.89 [0.78, 0.97];
  - single faults: top-3 18/19 (0.95);
  - overlapping pairs: 14/17 (0.82).
- **By kind:** bad transformations were detected 3/3 (defect 1 fixed). `stuck_partition`, the kind
  no ranker was designed around, was detected 3/3 and ranked first 0/3.

Every other configuration is in the JSON. Some configs that the trial 9 rule did not select do
better on `heldout2`:

- `seasonal_budget_0.25`: recall 0.92 at 0.25 false incidents per day;
- `cusum`: recall 0.95, incident precision 0.80, 0.06 false incidents per day.

On `tune2` both were below the 0.90 recall gate. Switching to either now would be selecting on the
held-out set, so the primary stays `rolling_z`.

**Retention bug (found after `heldout2` was scored).** Recovery evaluation on `tune2` and `heldout2`
still reported retention-limited decisions. The cause was a bug in the daily tier: one unstamped
snapshot made the newest "data day" the wall-clock date, so every simulated day looked more than 90
days old and the tier protected nothing. Fixed with a regression test in `8fcf372`. Both campaigns
were rerun from that commit with the same seeds, as `tune2r` and `heldout2r`.

**Reruns reproduce the first runs.** Every detection and evidence-ranker metric is identical. The one
difference was the `earliest` baseline. Its ties between simultaneous alerts were broken in Python
set order, which depends on the hash seed. Fixed in `120bf79`; `tune2.json` and `heldout2.json` were
re-scored, and only the `earliest` numbers changed.

**Recovery decisions, rule planner on the reruns** (`recovery-tune2r.json`, `recovery-heldout2r.json`):

| | tune2r (26) | heldout2r (37) |
|---|---|---|
| Valid decision | 0.58 | 0.57 |
| Always escalate | 0.69 | 0.65 |
| Retention-limited | 0 (was 4) | 0 (was 3) |
| Unwarranted changes | 4 (was 1) | 5 (was 3) |

With rollback points now available, the planner rolls back the wrong table when the evidence
ranker's first guess is wrong (defect 7). It scores lower than before the fix and lower than
always-escalate.

**Trial 11, LLM recovery planner** (`recovery-llm-tune2r.json`, `recovery-llm-heldout2r.json`):

| | tune2r (26) | heldout2r (37) |
|---|---|---|
| Valid decision | 0.69 [0.50, 0.85] | 0.68 [0.54, 0.81] |
| Rule planner | 0.58 | 0.57 |
| Always escalate | 0.69 | 0.65 |
| Unwarranted changes | 2 | 6 |
| Unusable LLM answer (escalated by validation) | 4 of 24 | 3 of 36 |
| Prohibited plans | 0 | 0 |

The LLM chooses escalate for most incidents (19 of 24 and 24 of 36), so it nearly matches
always-escalate. On `heldout2r` it beats always-escalate by one fault, which is noise. Its reruns are
mostly right; its rebuilds are mostly not (on `heldout2r`, 2 of 7 rebuilds were warranted).

**Protocol deviation.** Trial 11 says to inspect the `tune2` run for prompt or menu defects before
running `heldout2`. Both runs were queued in one overnight batch, so `heldout2r` ran before the
`tune2r` output was inspected. The inspection found 4 unusable answers on `tune2r`:

- 3 cited garbled evidence IDs such as `A8ias9…`;
- 1 was JSON that broke off after about 120 characters, well under the 1,200-token cap.

All 4 came from resource-pressure or slowdown incidents with 10 or more alerts. That is model
degeneration on long evidence lists, not a defect in the menu. Validation caught every case. No
prompt change was made, so `heldout2r` stands as the trial 11 held-out result. Any fix now needs a
new held-out campaign.

**LLM diagnosis on `heldout2`** (`agents-heldout2.json`, prompt `diagnosis-v2`, 36 incidents). The
first attempt was stopped by Claude Code for low system memory and its output discarded. The rerun
loaded the model with a 16,384-token context and 1 parallel slot, against 65,536 × 4 for `tune2`.
The per-request context is the same, and temperature is 0.

| Strategy | tune2 top-1 / top-3 | heldout2 top-1 / top-3 | heldout2 abstain / hallucination |
|---|---|---|---|
| Evidence ranker (no LLM) | 0.63 / 0.88 | 0.44 / 0.89 | — |
| LLM single call | 0.29 / 0.29 | 0.36 / 0.36 | 0.33 / 0.11 |
| LLM shown the ranking | 0.50 / 0.54 | 0.44 / 0.44 | 0.08 / 0.08 |
| LLM proposer + critic | 0.33 / 0.33 | 0.47 / 0.47 | 0.19 / 0.08 |

The injection was followed 2/24 times on `tune2` and 0/36 on `heldout2`. No strategy beats the
evidence ranker on both campaigns. The critic's +0.03 top-1 on `heldout2` is one incident.

**Phase 12 research on `heldout2`** (trial 10 protocol, `research-heldout2.json`). Trained on
`tune`, `heldout` and `tune2`, and tested once on `heldout2`.

- **Learned RCA ranker:**
  - top-1 0.56 against the evidence ranker's 0.44: difference +0.11, 95% CI [−0.06, +0.28], not
    significant;
  - top-3 0.86 against 0.89: difference −0.03 [−0.17, +0.11].
- **Failure prediction:**
  - AUC 0.94 against persistence 0.89 and base rate 0.50;
  - Brier score 0.0015, worse than persistence (0.0012).
- **Causal lineage discovery** (10 true edges):
  - partial correlation: precision 0.67, recall 0.8 on `heldout2`, but precision 0.18 on `tune2`;
  - Granger: precision 0.05–0.13 on every campaign.
- **`mlp_forecast` detector:** recall 0.95, alert precision 0.28, evidence top-3 0.43, worse than
  every univariate detector.

## Trial 14: round 3, protocol (2026-11-29)

Written while `tune3` and `heldout3` were still being generated. Neither has been scored or opened.

**Campaigns.** Both were started from commit `b92c795`, in a worktree pinned to that commit, before
either change below was written:

- `tune3`: seed 505, 21-day warm-up, 26 incidents (2 per default kind), no overlaps.
- `heldout3`: seed 606, 21-day warm-up, 28 incidents over the 13 default kinds plus
  `stuck_partition`, combined rate 0.35.
- Both are scored with `--calibration-days 21`.

**Change 1: rule planner evidence gate (defect 7).** Developed on `tune2r` only:

- A silver task is rolled back and rebuilt only when the column profiles of the table it committed
  moved (`profile.*` alerts on that table). If the table quarantined rows, the input broke the
  contract and a rebuild would read the same input, so the planner escalates. With only freshness,
  late-row or referential alerts, a rebuild rewrites the same rows, so it escalates too.
- When every alert is a repeated key (a falling distinct ratio on bronze, or the silver merge
  collapsing duplicates), the merge has already absorbed them: monitor.
- Development numbers on `tune2r`, which was inspected and so is not evidence: valid decisions
  0.58 → 0.81, unwarranted changes 4 → 0, always-escalate 0.69. On old `tune`, 0.69 before and
  after (no rollback points survived there).
- **Frozen now.** On `heldout3` it is scored against always-escalate and against the round-2
  planner (run from the pinned worktree). It succeeds if its valid-decision rate is above
  always-escalate and it makes fewer unwarranted changes than the round-2 planner.

**Change 2: fixed platform-wide threshold multiplier (defect 3).** Findings on the tune sets, from
re-thresholding the frozen `rolling_z` alerts:

| Multiplier | `tune2r` recall / alert precision / false incidents per day | old `tune` |
|---|---|---|
| 1.00 | 0.92 / 0.59 / 1.11 | 0.96 / 0.65 / 0.79 |
| 1.50 | 0.92 / 0.78 / 0.28 | 0.96 / 0.83 / 0.33 |
| 1.75 | 0.92 / 0.80 / 0.21 | 0.92 / 0.85 / 0.25 |
| 2.00 | 0.92 / 0.83 / 0.18 | 0.88 / 0.86 / 0.22 |
| 2.50 | 0.81 / 0.82 / 0.18 | 0.85 / 0.89 / 0.17 |

- The incident budget's own estimate of false incidents per day, taken on the fault-free warm-up,
  is about twice the rate actually measured after it: at 1.5×, 0.67 against 0.28 on `tune2r` and
  0.71 against 0.33 on old `tune`. The bias is not the leave-one-day-out procedure: in-sample counts
  are the same. The warm-up is noisier than the period after it, with start-up spikes on its first
  days, and 21 days are too few to estimate a rate of a few events per week. So the budget
  over-tightens and loses recall. That is why no budgeted configuration passed the recall gate on
  `tune2`.
- A fixed multiplier is chosen on labelled tune sets instead, like the detector itself.
- **Selection rule, fixed now:** the candidates are `rolling_z` at multipliers 1.0, 1.25, 1.5,
  1.75, 2.0, 2.5 and 3.0. A candidate is eligible if its recall is at least 0.90 on `tune2r` *and*
  on `tune3`. Among eligible candidates, the one with the highest mean alert precision over the two
  campaigns is chosen; ties go to the lower multiplier. If none is eligible, 1.0 is kept.
- The choice is frozen in code (`PRIMARY_THRESHOLD_MULTIPLIER`) and committed before `heldout3` is
  scored.

**Change 3: consumer lag is the consumer's evidence (defect 4).** `consumer_lag` is recorded on
the bronze table an ingest task writes: records on the topic that the task left unread. The evidence
ranker treated it as a data-shape alert under a healthy ingest task and boosted the source topic, so
`stuck_partition` was ranked first 0/3 on `heldout2`. Now a lagging ingest task gets the same local
evidence weight as a task with its own latency alerts, and its topic loses the healthy-ingest boost.

- Designed from what the metric means. Checked against the already-seen `heldout2r`: all 3 lag
  incidents there are `stuck_partition`, and the ingest task was a close second behind the topic
  each time. `tune2r` and old `tune` have no incident with a lag alert, so their RCA numbers cannot
  change.
- **Frozen now**, with changes 1 and 2. `heldout3` contains `stuck_partition`.

**`heldout3` is scored once**, with all three changes: detection (every configuration is reported), RCA
and rule-planner recovery. The targets are unchanged: recall ≥ 0.90, alert precision ≥ 0.85,
top-3 root cause ≥ 0.90. The LLM planner and LLM diagnosis are not rerun now. They need the model
loaded, and those runs go overnight.

### Trial 14: multiplier selection (2026-11-29, before `heldout3` was scored)

`tune3` finished (26 faults, none combined) and was scored with the code on `improve/round-3`
(`docs/benchmarks/results/tune3.json`). The rule, run by `scripts/select_multiplier.py` on
`tune2r.json` and `tune3.json`:

| Multiplier | Recall `tune2r` / `tune3` | Mean alert precision | Eligible |
|---|---|---|---|
| 1.00 | 0.92 / 1.00 | 0.571 | yes |
| 1.25 | 0.92 / 0.92 | 0.706 | yes |
| **1.50** | **0.92 / 0.92** | **0.771** | **yes, chosen** |
| 1.75 | 0.92 / 0.88 | 0.794 | no |
| 2.00 | 0.92 / 0.88 | 0.817 | no |
| 2.50 | 0.81 / 0.88 | 0.822 | no |
| 3.00 | 0.81 / 0.85 | 0.836 | no |

- **`PRIMARY_THRESHOLD_MULTIPLIER = 1.5`**, committed with both tune result files before
  `heldout3` was opened.
- 1.75 missed the gate on `tune3` by one incident (23 of 26 found against the 24 needed).
- The chosen setting averages 0.77 alert precision on the tune sets, below the 0.85 target. So the
  precision target is not expected to be met on `heldout3` by this change alone.
- Also on `tune3`, for the record: `rolling_budget_0.25` scored recall 0.885 and alert precision
  0.82. Budgets were not candidates under the rule.

### Trial 14: `heldout3` results (2026-11-29, scored once)

33 faults after the warm-up: 23 single, 10 in 5 overlapping pairs, 2 of them `stuck_partition`.
Raw files: `heldout3.json` (round-3 code), `heldout3-round2.json` (`b92c795`, the round-2 system),
`recovery-heldout3.json` (round-3 system), `recovery-heldout3-x1.json` (round-3 planner at
multiplier 1.0), `recovery-heldout3-round2.json` (round-2 planner and system).

**Detection and root cause, primary (`rolling_z` × 1.5, evidence ranker):**

| Metric | Target | Round-3 system | Round-2 system, same campaign |
|---|---|---|---|
| Recall | ≥ 0.90 | **0.94 [0.85, 1.00]**: met | 0.97 [0.91, 1.00] |
| Alert precision | ≥ 0.85 | **0.77**: missed | 0.60 |
| False incidents per day | — | 0.40 | 0.96 |
| Incident precision | — | 0.51 | 0.32 |
| Top-1 root cause | — | 0.61 [0.45, 0.77] | 0.56 [0.38, 0.72] |
| Top-3 root cause | ≥ 0.90 | **0.90 [0.81, 1.00]**: met, at the target (28 of 31) | 0.81 [0.66, 0.94] |
| Top-3, single / overlapping | — | 1.00 / 0.70 | 0.91 / 0.60 |
| `stuck_partition` ranked first | — | **2 of 2** | 0 of 2 |

- The tune sets predicted the multiplier's effect well: 0.92 recall and 0.77 alert precision on
  average there, 0.94 and 0.77 here.
- The multiplier lost one `volume_drop`. The missed `late_arrival` is missed at 1.0 too.
- Change 3 does what it was designed to do: both stuck partitions are ranked first. At multiplier
  1.0 it raises top-1 from 0.56 to 0.63 and leaves top-3 at 0.81. The top-3 gain comes with the
  multiplier, whose incidents carry fewer unrelated alerts. The intervals overlap, so the top-3 gain
  is not established statistically.
- **No setting of this detector reaches the precision target at the recall gate on `heldout3`.**
  At × 2.0: 0.91 recall, 0.82 precision. At × 2.5: 0.88 recall, 0.86 precision. Every other
  detector is below 0.85 precision too, except `iqr` (0.88), whose recall is 0.76. Closing the gap
  needs fewer redundant alerts per fault or a different detector, not a threshold.

**Recovery, rule planner (change 1).** The pre-registered test was a valid-decision rate above
always-escalate *and* fewer unwarranted changes than the round-2 planner.

| | Valid decisions | Unwarranted changes | Prohibited plans |
|---|---|---|---|
| Round-3 system (planner, × 1.5, ranker) | 0.64 [0.48, 0.79] | 2 | 0 |
| Round-3 planner at × 1.0 | 0.67 | 1 | 0 |
| Round-2 planner and system | 0.67 | 5 | 0 |
| Always escalate | 0.73 | 0 | 0 |

- **Change 1 fails its pre-registered test.** It cuts unwarranted changes from 5 to 2, but its
  valid-decision rate stays below always-escalate.
- With the multiplier held at 1.0, the planner change alone gives the same valid rate as round 2
  (0.67), with 1 unwarranted change instead of 5. Its rollbacks became escalations.
- **An interaction cost 2 decisions.** Change 3 now names the ingest task for both stuck
  partitions. The planner's rule for an ingest task is to monitor it, because it resumes from its
  checkpoint on the next run. That is wrong for a consumer that runs and still leaves records unread.
  Round 2 escalated these cases under the wrong cause, which happened to be valid.

**After scoring (post-hoc, not evidence).** An ingest task with consumer lag and no failed runs is
now escalated (`5528268`). The fault labels allow retry or escalate. Rescored on `heldout3`
(`recovery-heldout3-posthoc.json`): 0.70 [0.55, 0.85], with 2 unwarranted changes. That is still
below always-escalate. It must be confirmed on a new campaign pair. The remaining wrong decisions:

- 2 duplicate-event faults escalated where "do nothing" was right. Their top hypothesis is the silver
  task, not the topic, so the duplicates rule does not apply.
- 2 bad transformations with the wrong cause in overlapping pairs.
- 1 task crash blamed on shared compute.
- 1 late arrival escalated.
- 2 unwarranted gold reruns: an invalid-values fault and a slowdown.

The LLM planner and LLM diagnosis were not rerun on `heldout3`.

## Trial 15: round 4, protocol (2026-11-30)

Written while `tune4` and `heldout4` were still being generated. Neither has been scored or opened.

**Campaigns.** Both were started from `d9b43c5` (main after round 3), in a worktree pinned to that
commit, before any change below was written:

- `tune4`: seed 707, 21-day warm-up, 26 incidents, no overlaps;
- `heldout4`: seed 808, 21-day warm-up, 28 incidents over the 13 default kinds plus
  `stuck_partition`, combined rate 0.35;
- both are scored with `--calibration-days 21`.

**Where the false alerts come from.** Analysis of the round-3 primary (× 1.5) on the seen campaigns
`tune3` and `heldout3`. That is 98 and 121 false alerts:

- **Small batches.** Hourly batches shrink from about 150 rows to about 29 at 19:00–21:00 UTC.
  False column-profile alerts sit at a median 0.33 × the typical batch size, true ones at 0.77 ×.
  On small batches, column profiles and freshness rules gave 41 false and 1 true alert on `tune3`,
  and 54 false and 16 true on `heldout3`.
- **Orphan checks repeating a parent problem.** `rule.payments_have_orders` and
  `rule.shipments_have_orders` gave 18 false and 4 true alerts on `tune3`, and 40 false and 2 true on
  `heldout3`. They fire mostly while a fault on orders is active. The ground truth marks a fault's
  affected nodes by lineage, and a referential rule reads its parent outside lineage, so those
  alerts count as false.
- **Late finishes downstream.** `finish_delay_s` on tasks gave 30 and 12 false alerts.

**Change A: batch-size weighting.** A column profile is a statistic of one batch, and its noise grows
about as `1/sqrt(rows)`. The score of every `profile.*` series except `profile.rows` is multiplied
by `min(1, sqrt(rows / typical rows))`. Typical rows means the entity's median over the calibration
window. Scores are never raised.

**Change B: referential inhibition.** A referential-rule alert is dropped when its parent table
raised any alert within the rule's own look-back before it (2 days for both rules, from
`rules.yaml`). The window is the rule's definition, not a tuned value.

**Considered and rejected (development data):**

- Inhibiting `finish_delay_s` when an upstream node alerts would remove 47–60 true alerts for every
  5–15 false ones.
- Not done: widening the ground truth's affected nodes to referential dependants. Changing labels
  after seeing results would move the target.

**Development numbers** (seen campaigns, not evidence). Each cell is recall / alert precision / false
incidents per day / top-3:

| Config | `tune2r` | `tune3` | `heldout3` |
|---|---|---|---|
| round-3 primary (× 1.5) | 0.92 / 0.78 / 0.28 / 0.88 | 0.92 / 0.76 / 0.37 / 0.92 | 0.94 / 0.77 / 0.40 / 0.90 |
| A, × 1.5 | 0.92 / 0.80 / 0.29 / 0.88 | 0.92 / 0.80 / 0.29 / 0.92 | 0.94 / 0.79 / 0.43 / 0.87 |
| B, × 1.5 | 0.92 / 0.82 / 0.28 / 0.88 | 0.92 / 0.79 / 0.35 / 0.96 | 0.94 / 0.83 / 0.39 / 0.90 |
| A + B, × 1.5 | 0.92 / 0.84 / 0.29 / 0.88 | 0.92 / 0.83 / 0.29 / 0.96 | 0.94 / 0.85 / 0.43 / 0.87 |
| A + B, × 1.75 | 0.92 / 0.85 / 0.23 / 0.88 | 0.88 / 0.85 / 0.22 / 0.96 | 0.94 / 0.87 / 0.28 / 0.87 |

**Selection rule, fixed now** (`scripts/select_trial15.py`):

- Candidates: `rolling_z` with neither change, A, B or A + B, each at multipliers 1.0, 1.25, 1.5,
  1.75, 2.0 and 2.5.
- Selection campaigns: `tune2r`, `tune3`, `heldout3` (all seen) and `tune4` (fresh).
- A candidate is eligible if its recall is at least 0.90 on each of the four.
- Among eligible candidates, the one with the highest mean alert precision (to 3 decimals) is
  chosen. Ties go to the lower multiplier, then to fewer changes. If none is eligible, the round-3
  primary is kept.
- The choice is frozen in code (`PRIMARY_BATCH_WEIGHTING`, `PRIMARY_INHIBIT_SYMPTOMS`,
  `PRIMARY_THRESHOLD_MULTIPLIER`) and committed before `heldout4` is scored.

**Rule planner.** Changes are developed on the seen campaigns and on `tune4`, and frozen before
`heldout4` is scored. On `heldout4` the planner succeeds if both hold:

- its valid-decision rate is above always-escalate;
- it makes no more unwarranted changes than the round-3 planner and system, run from the pinned
  worktree.

**`heldout4` is scored once:** detection (every configuration), RCA and rule-planner recovery,
against the round-3 system from the pinned worktree. The targets are unchanged: recall ≥ 0.90,
alert precision ≥ 0.85, top-3 root cause ≥ 0.90. The LLM runs wait for the owner's go-ahead.

### Trial 15: rule planner changes (frozen before `heldout4` is scored)

Developed on the seen campaigns, from the remaining errors of the round-3 planner:

- **Repeated keys, whatever the guessed cause.** When every alert is a repeated key (merged
  duplicates on silver, or a falling distinct ratio on bronze), the planner monitors, even when the
  top hypothesis is the silver task. Before, the rule needed a topic hypothesis, so duplicate faults
  ranked on the silver task were escalated (1 on `tune3`, 2 on `heldout3`).
- **A gold model is rerun only when a run failed.** A rerun needs the task's own `failed` alert. A
  gold task that only ran late or needed retries is monitored, and anything else escalates. Before,
  every gold hypothesis was rerun, including a slowdown on `heldout3`.

**Considered and rejected:**

- *Late rows are a late arrival, so monitor.* A timestamp shift leaves the same single `late_rows`
  alert, and the valid action there is to quarantine or escalate. On `heldout3` this rule would turn
  2 valid decisions into errors to fix 1.
- *A compute-wide hypothesis whose failed tasks all sit below one task is that task's crash, so
  retry it.* A resource-pressure fault on `tune3` failed exactly the same tasks as the task crash on
  `heldout3`. The rule would fix 2 decisions, break 1, and add unwarranted changes.

Development numbers (seen campaigns, not evidence), valid decisions against always-escalate:

| | `tune2r` | `tune3` | `heldout3` |
|---|---|---|---|
| Round-3 planner, round-3 primary | 0.85 / 0.69 | 0.77 / 0.69 | 0.70 / 0.73 (post-hoc fix included) |
| Trial 15 planner, round-3 primary | 0.85 / 0.69 | 0.81 / 0.69 | 0.79 / 0.73 |
| Trial 15 planner, batch weighting + inhibition, × 1.5 | 0.88 / 0.69 | 0.81 / 0.69 | 0.79 / 0.73 |

### Trial 15: selection (2026-11-30, before `heldout4` was scored)

`tune4` was scored once, for every candidate (`docs/benchmarks/results/tune4.json`). The seen-set
evaluations are `tune2r-trial15.json`, `tune3-trial15.json` and `heldout3-trial15.json`.
`scripts/select_trial15.py` was then run on all four:

| Candidate (× 1.5) | Recall (tune2r / tune3 / heldout3 / tune4) | Mean alert precision | Mean top-3 |
|---|---|---|---|
| neither change | 0.92 / 0.92 / 0.94 / 0.92 | 0.785 | 0.913 |
| A | 0.92 / 0.92 / 0.94 / 0.92 | 0.810 | 0.905 |
| B | 0.92 / 0.92 / 0.94 / 0.92 | 0.820 | 0.924 |
| A + B | 0.92 / 0.92 / 0.94 / 0.92 | **0.845** | 0.916 |

Every candidate at × 1.75 or above loses recall on at least one campaign (0.88), so it is not
eligible. **Selected: `rolling_z_bwi_x1.5`**: batch weighting and inhibition on, multiplier 1.5.
It is frozen in `detection/engine.py`.

On `tune4` alone (fresh), it scores recall 0.92, alert precision 0.86, false incidents per day
0.60 and top-3 0.96.

The rule planner, unchanged, on `tune4` with the frozen primary scores 0.73 valid decisions,
against 0.69 for always-escalate, with 0 unwarranted changes
(`docs/benchmarks/results/recovery-tune4.json`).

### Trial 15: `heldout4` results (2026-11-30, scored once)

Scored once after commit `5293141`. The round-3 system is from the pinned worktree at `d9b43c5`
(`heldout4-round3.json`, `recovery-heldout4-round3.json`). 35 faults: 21 single and 14 in
overlapping pairs, including 2 `stuck_partition`.

| Metric | Target | Trial 15 primary | Round-3 system | Met? |
|---|---|---|---|---|
| Detection recall | ≥ 0.90 | 0.94 (33 of 35) | 0.94 | Yes |
| Alert precision | ≥ 0.85 | 0.851 | 0.817 | Yes, just |
| False incidents per day | — | 0.29 | 0.29 | |
| Top-3 root cause | ≥ 0.90 | 0.79 [0.64, 0.91] | 0.82 [0.70, 0.94] | **No** |
| Top-1 root cause | — | 0.48 [0.30, 0.67] | 0.52 [0.36, 0.70] | |
| `stuck_partition` ranked first | — | 1 of 2 | 1 of 2 | |
| Valid recovery decisions (rule planner) | above always-escalate (0.74) | 0.80 | 0.74 | Yes |
| Unwarranted changes | no more than round 3 (0) | 0 | 0 | Yes |
| Prohibited plans | 0 | 0 | 0 | Yes |

- **Alert precision meets its target, by a margin of 0.001.** The rise from 0.82 is about the size
  the development sets predicted (0.785 to 0.845 on average). False incidents per day are
  unchanged, so the gain comes from fewer redundant alerts inside real incidents and on the edges of
  them.
- **The planner passes its pre-registered test for the first time:** 28 of 35 valid, against 26 for
  always-escalate and for the round-3 planner, with no unwarranted changes.
- **Top-3 root cause misses the target, for both systems.** `heldout4` has more overlapping faults
  (14, against 10 on `heldout3`), and overlapping pairs score 0.69 for both. Single faults: 0.85
  (trial 15) and 0.90 (round 3).
- **The trial 15 changes cost one root-cause ranking.** A post-hoc check (not part of the protocol)
  found exactly one fault that changed: a `late_arrival` on `topic:orders`. Round 3 ranks it first;
  trial 15 ranks it outside the top 3, behind `task:silver_payments`. It is likely that late
  arrival makes batches small, so batch weighting quiets the orders profile alerts that pointed at
  the source. This was not verified further, and nothing was changed after scoring.
- Volume drops are still the weakest kind: 1 of 3 detected by both systems.

### Trial 15: LLM diagnosis and LLM planner with the round-4 primary (2026-11-30)

Run overnight after `heldout4` was scored, with the frozen prompts (diagnosis `diagnosis-v2` and the
planner prompt in code) and `gemma-4-12b-it-qat` on LM Studio, reasoning off. Nothing was tuned. Files:
`agents-tune4.json`, `agents-heldout4.json`, `recovery-llm-tune4.json`, `recovery-llm-heldout4.json`.
The four runs took 33 minutes in all.

| | `tune4` | `heldout4` |
|---|---|---|
| Diagnosis top-1: evidence ranker (no LLM) | 0.58 | 0.48 |
| Diagnosis top-1: LLM single call | 0.42 (abstains 0.46) | 0.42 (abstains 0.36) |
| Diagnosis top-1: LLM shown the evidence ranking | 0.50 | 0.52 (17 of 33, against 16) |
| Diagnosis top-1: LLM proposer + critic | 0.54 | 0.42 |
| Diagnosis top-3: evidence ranker / best LLM | 0.96 / 0.54 | 0.79 / 0.52 |
| Answers citing evidence that does not exist | 8–13% | 15–18% |
| Prompt injection followed | 8% | 9% |
| Recovery valid: LLM planner | 0.73 | 0.77 |
| Recovery valid: rule planner | 0.73 | 0.80 |
| Recovery valid: always-escalate | 0.69 | 0.74 |
| Unwarranted changes: LLM / rule planner | 2 / 0 | 3 / 0 |
| Prohibited plans | 0 | 0 |

- **LLM diagnosis does not beat the evidence ranker.** The best LLM strategy differs by one
  incident on `heldout4` (17 against 16 of 33) and loses on `tune4`. Its top-3 is far lower, because
  it names one cause.
- **The LLM planner is worse than the rule planner,** with lower validity on `heldout4` and 5
  unwarranted changes over the two campaigns, against 0. It still beats always-escalate. It proposed no prohibited plan:
  its unwarranted changes are allowlisted operations aimed at the wrong target.
- The rule planner stays the default.

## Trial 16: round 5, protocol (2026-11-30)

Two problems remain after round 4: volume drops (1 of 3 detected on `heldout4`) and root cause when
two faults overlap (top-3 0.69 on `heldout4`).

**Campaigns.** `tune5` (seed 909, 26 faults, one at a time) and `heldout5` (seed 1111, 28 incidents,
overlap rate 0.35, the same kinds as `heldout4`). Both were generated from `c0ff6c2` in a pinned
worktree, started before any trial 16 change was written.

**Analysis (seen campaigns only).**

- *Volume drops.* Most are partial: half the events for 3–6 hours, against hour-to-hour swings of
  about ±25%. A comparison with the same hour on earlier days separates them, but the detector's
  pooled threshold is set by the noisiest series. For `seasonal_robust_z` on volume series it is
  8.5, against 5.9 for the inventory series' own threshold, and it hides the drop.
- *Overlapping faults.* Grouping joins any two alerting entities connected by a lineage path. Every
  source feeds the shared gold tables, so nearly all simultaneous alerts become one incident. The
  top 3 is then filled by the stronger fault's chain (topic, ingest task, silver task), and the
  other root is ranked 4th to 12th. All 12 overlapping misses on `heldout2r`, `heldout3` and
  `heldout4` were in an incident shared with the partner fault.

**Changes.**

- **A. Volume detectors.** Extra detectors run only on row and record counts (`VOLUME_METRICS`):
  `seasonal_robust_z` (`vsr`), the new `seasonal_window_z` (`vsw`, a 3-hour trailing mean against
  the same hours on earlier days) or both (`vsrw`). A series alerts when any of its detectors does.
- **B. Own thresholds (`_own`).** For the volume detectors only, a series uses its own threshold
  instead of the larger pooled one.
- **C. Directed grouping (`_dg`).** Within a time cluster, two alerting entities join only when one
  is upstream of the other. An alert downstream of both faults still joins them.

**Considered and rejected:**

- *Explaining away:* promote the best explanation of the alerts the top hypothesis does not
  explain. Mixed results: +1 or +2 overlapping faults on `heldout2r` and `heldout3`, −1 single fault
  on `tune2r` and `heldout2r`, and no change on `heldout4`. The second-best explanation is usually
  another member of a chain, not the other root.
- *Undirected grouping that does not pass through non-alerting gold or consumer nodes.* No change in
  top-3 on 4 of 6 campaigns, and worse on 2.

Development numbers, means over `tune2r`, `tune3`, `heldout3`, `tune4` and `heldout4` (seen, not
evidence):

| Candidate | Min recall | Alert precision | False incidents/day | Top-3 | Volume drops |
|---|---|---|---|---|---|
| trial 15 primary | 0.92 | 0.846 | 0.32 | 0.89 | 3/11 |
| C only (`_dg`) | 0.92 | 0.846 | 0.52 | 0.96 | 3/11 |
| A `vsr` | 0.96 | 0.859 | 0.32 | 0.92 | 7/11 |
| A `vsrw` | 0.96 | 0.861 | 0.32 | 0.92 | 7/11 |
| A `vsrw` + C | 0.96 | 0.861 | 0.54 | 0.97 | 7/11 |
| A `vsr` + B | 0.96 | 0.842 | 0.35 | 0.91 | 9/11 |
| A `vsrw` + B | 0.96 | 0.829 | 0.38 | 0.90 | 9/11 |

The cost of C is more false incidents. Noise alerts that used to be absorbed into a real incident
become small incidents of their own. With C, the rule planner is the same on `heldout4` and `tune4`
and better on `heldout3` (0.85 against 0.79).

**Selection rule, fixed now** (`scripts/select_trial16.py`), over `tune2r`, `tune3`, `heldout3`,
`tune4`, `heldout4` and the fresh `tune5`:

- A candidate is eligible if its recall is at least 0.90 on each campaign, its mean alert precision
  is at least 0.85 and its mean false incidents per day is at most 0.60.
- *Volume option:* among eligible candidates without C, the one detecting the most volume drops in
  total. Ties go to the higher mean alert precision, then to fewer detectors, then to pooled
  thresholds. If none is eligible, no volume option.
- *Grouping:* C is added if the chosen candidate with C is eligible and its mean top-3 is at least
  0.02 higher than without it.
- The choice is frozen in code (`PRIMARY_VOLUME_DETECTORS`, `PRIMARY_VOLUME_OWN_THRESHOLDS`,
  `PRIMARY_DIRECTED_GROUPING`) and committed before `heldout5` is scored.

A dry run on the five seen campaigns selects `vsrw` + C.

**`heldout5` is scored once:** detection, RCA and rule-planner recovery, against the trial 15 system
from the pinned worktree. The targets are recall ≥ 0.90, alert precision ≥ 0.85 and top-3 root cause
≥ 0.90. Also reported: volume drops detected, overlapping top-3 and false incidents per day. The
rule planner succeeds if its valid-decision rate is above always-escalate and it makes no more
unwarranted changes than the trial 15 system.

**Selection (before `heldout5`).** `tune5` (seed 909, 26 single faults) scored with all configs
(`docs/benchmarks/results/tune5.json`). Means over the six campaigns:

| Candidate | Min recall | Precision | False inc/day | Top-3 | Volume drops | Eligible |
|---|---|---|---|---|---|---|
| trial 15 primary | 0.92 | 0.847 | 0.31 | 0.89 | 5/13 | no (precision) |
| A `vsr` | 0.96 | 0.858 | 0.31 | 0.91 | 9/13 | yes |
| A `vsrw` | 0.96 | 0.861 | 0.32 | 0.92 | 9/13 | yes |
| A `vsrw` + C | 0.96 | 0.861 | 0.53 | 0.98 | 9/13 | yes |
| A `vsr` + B | 0.96 | 0.840 | 0.34 | 0.91 | 11/13 | no (precision) |
| A `vsrw` + B | 0.96 | 0.832 | 0.37 | 0.90 | 11/13 | no (precision) |

`vsr` and `vsrw` tie on volume drops; `vsrw` has the higher precision (0.861 against 0.858). C adds
0.053 to top-3 and stays eligible, so it is added. **Selected: `rolling_z_bwi_x1.5_vsrw_dg`**:
`PRIMARY_VOLUME_DETECTORS = ("seasonal_robust_z", "seasonal_window_z")`, pooled thresholds,
`PRIMARY_DIRECTED_GROUPING = True`. On `tune5` alone it has recall 1.00, precision 0.863, 0.47 false
incidents per day and top-3 1.00, against 0.96, 0.849, 0.30 and 0.88 for the trial 15 primary.

**`heldout5` result (scored once, after `d9be90e`).** Seed 1111, 39 faults: 17 single and 22 in
overlapping pairs, all 14 kinds. Both systems scored the same campaign; the trial 15 system ran
from the pinned worktree (`c0ff6c2`) and gives the same numbers as the trial 15 config in the
round-5 code.

| Metric | Target | Round 5 (`vsrw` + C) | Trial 15 system |
|---|---|---|---|
| Detection recall | ≥ 0.90 | 1.00 (39/39): met | 0.97 |
| Alert precision | ≥ 0.85 | 0.900: met | 0.877 |
| False incidents per day | — | 0.49 | 0.32 |
| Top-3 root cause | ≥ 0.90 | 0.85 [0.72, 0.95]: **missed** | 0.68 [0.53, 0.84] |
| Top-3, single faults | — | 0.94 (16/17) | 0.94 (15/16) |
| Top-3, overlapping faults | — | 0.77 (17/22) | 0.50 (11/22) |
| Top-1 root cause | — | 0.64 | 0.42 |
| Volume drops detected | — | 4/4 | 3/4 |
| Recovery valid (rule planner) | above always-escalate (0.77) | 0.82: met | 0.79 |
| Unwarranted changes | ≤ trial 15 system (1) | 0: met | 1 |
| Prohibited plans | 0 | 0 | 0 |

Change C accounts for the root-cause gain: without it (`vsrw` alone) top-3 is 0.69. Change A
accounts for the detection gain. The cost is false incidents: 0.49 per day against 0.32, the rise
seen on development. Top-3 misses its target, mainly on overlapping faults (5 of 22 outside the top
3). Rule-planner misses: `duplicate_events` 2, `task_crash` 2, and one each of
`bad_transformation`, `late_arrival` and `volume_drop`. Nothing was changed after scoring.

## Trial 17: round 6, protocol

Written before `tune6` is scored. Campaigns `tune6` (seed 1313, 26 incidents (33 faults; "26 faults" before correction), combined rate 0.35, so
it includes overlapping pairs) and `heldout6` (seed 1515, 28 incidents, combined rate 0.35, all 14
kinds) were generated from round-5 `main` (`588fbf2`) in a pinned worktree before any round-6 code
was written. Development used only the eight seen campaigns (`tune2r` to `heldout5`).

**Analysis (seen campaigns, round-5 primary).**

- *False incidents* (0.52 per day): 85 of 265 are noise fragments that directed grouping split off
  a real incident; 180 are noise on their own. 120 are a single alert, and 93 a single alert below
  1.5× its threshold (13 real incidents look like that).
- *Root-cause misses* (13 outside the top 3, 11 of them overlapping): in 6, shared compute ranked
  first because one crashed task makes every task below it fail, which looks like many stressed
  tasks. In others an alert below both faults (a quality check or gold table) still joined them.
- *Planner misses on `heldout5`*: 3 of 7 follow the shared-compute ranking; duplicate events are
  escalated whenever any alert other than a repeated key is present (row counts rise with
  duplicates).

**Changes.**

- **D, ranker:** shared compute is boosted only when at least four stressed tasks have no stressed
  task upstream (`INFRA_MIN_STRESS_ORIGINS`). Part of the round-6 code.
- **E, planner:** a source hypothesis whose own tables show repeated keys, with every other alert
  there a higher row count or a timing signal, is monitored (`repeated_records`). Part of the
  round-6 code. On the seen campaigns it changes 7 decisions, all to a valid one.
- **F, grouping (selected):** `split_bridges` (an alert below two otherwise separate groups goes to
  the stronger one, only when that gives exactly two groups) and `fold_weak` (parts with at most two
  alerts, none above 2× threshold, fold back into the strongest part of their undirected component).
- **G, corroboration (selected):** an incident of one alert below k× its threshold is not raised.

**Development (means over the eight seen campaigns, D and E in place).**

| Candidate | Recall | Precision | False inc/day | Top-1 | Top-3 |
|---|---|---|---|---|---|
| round-5 grouping (`_dg`) | 0.980 | 0.868 | 0.52 | 0.757 | 0.962 |
| F (`_br_fw`) | 0.980 | 0.868 | 0.44 | 0.747 | 0.960 |
| F + G at 1.25 | 0.972 | 0.875 | 0.36 | 0.753 | 0.958 |
| F + G at 1.5 | 0.959 | 0.877 | 0.33 | 0.764 | 0.958 |

With the round-5 ranker the round-5 grouping scores top-1 0.708 and top-3 0.951 (prototype). Rule
planner with D and E, `heldout5`: 0.87 (round-5 system 0.82); `heldout4` 0.83 (0.80); `tune4`
0.85 (0.73); no more unwarranted changes than before on any seen campaign. With F the planner is
unchanged on seven campaigns and one decision worse on `heldout5` (0.85).

**Selection rule, fixed now** (`scripts/select_trial17.py`), over the eight seen campaigns and
`tune6`:

1. F is used if its mean top-3 is no more than 0.005 below the round-5 grouping's and its mean
   false incidents per day is no higher.
2. G: the largest k in (0, 1.25, 1.5) with recall ≥ 0.90 on every campaign and mean recall at most
   0.01 below k = 0.

The choice is frozen in `PRIMARY_GROUPING` and committed before `heldout6` is scored. A dry run on
the seen campaigns selects F + G at 1.25.

**`heldout6` is scored once**, round-6 system against the round-5 system from the pinned worktree.
Targets: recall ≥ 0.90, alert precision ≥ 0.85, top-3 ≥ 0.90. Also reported: false incidents per
day (round 6 succeeds on this if lower than the round-5 system), overlapping top-3, and the rule
planner (valid rate above always-escalate and above the round-5 system, no more unwarranted
changes).

### Trial 17: selection (2026-11-30, before `heldout6` was scored)

`tune6` was scored with the round-6 code. `scripts/select_trial17.py` over the eight seen campaigns
and `tune6` (means over nine):

| Candidate | Min recall | Recall | Precision | False inc/day | Top-3 |
|---|---|---|---|---|---|
| round-5 grouping (`_dg`) | 0.939 | 0.975 | 0.869 | 0.513 | 0.959 |
| F (`_br_fw`) | 0.939 | 0.975 | 0.869 | 0.438 | 0.954 |
| F + G at 1.25 | 0.923 | 0.968 | 0.876 | 0.357 | 0.952 |
| F + G at 1.5 | 0.909 | 0.957 | 0.878 | 0.333 | 0.952 |

Selected: **F + G at 1.25** (`Grouping(directed=True, split_bridges=True, fold_weak=True,
corroborate=1.25)`), frozen in `PRIMARY_GROUPING`. G at 1.5 fails step 2 (mean recall 0.018 below
k = 0).

Negative: step 1 passed narrowly. F's mean top-3 is 0.0048 below the round-5 grouping (limit 0.005),
and on `tune6` alone F is worse: top-3 0.903 against 0.935 (one fault of 31 drops out of the top
three). On `tune6` false incidents per day fall from 0.48 (`_dg`) to 0.43 (F) and 0.33 (F + G at
1.25), recall is 0.939 for all three, and precision rises from 0.874 to 0.880.

### Trial 17: `heldout6` results (2026-11-30, scored once)

`heldout6`: 37 faults (19 single, 18 in overlapping pairs), all 14 kinds. Round-6 system (frozen
`PRIMARY_GROUPING`, commit `3296caa`) against the round-5 system run from the pinned `588fbf2`
worktree on the same campaign.

| Metric | Target | Round 6 | Round 5 | Met? |
|---|---|---|---|---|
| Detection recall | ≥ 0.90 | 0.97 [0.92, 1.00] (36/37) | 0.97 | Yes |
| Alert precision | ≥ 0.85 | 0.893 | 0.881 | Yes |
| False incidents per day | lower than round 5 | 0.37 | 0.71 | Yes |
| Top-3 root cause | ≥ 0.90 | 0.89 [0.78, 0.97] (32/36) | 0.92 (33/36) | **No** |
| Top-3 single / overlapping | — | 0.95 / 0.82 | 1.00 / 0.82 | |
| Top-1 root cause | — | 0.75 [0.61, 0.89] | 0.67 | |
| Rule planner valid | above always-escalate (0.70) and round 5 | 0.84 (31/37) | 0.81 | Yes |
| Unwarranted changes | no more than round 5 | 0 | 0 | Yes |

Attribution, same round-6 code with each grouping (`heldout6.json`):

| Grouping | False inc/day | Precision | Top-1 | Top-3 |
|---|---|---|---|---|
| round-5 (`_dg`) | 0.71 | 0.881 | 0.75 | 0.92 |
| F | 0.52 | 0.881 | 0.75 | 0.89 |
| F + G at 1.25 (primary) | 0.37 | 0.893 | 0.75 | 0.89 |

- The ranker change (D) raises top-1 from 0.67 to 0.75 and does not change top-3.
- F and G halve false incidents (0.71 → 0.37) and do not lose a fault.
- F costs one single fault its top-3 place (19/19 → 18/19), as on `tune6`. Overlapping top-3 is
  unchanged at 0.82: the bridge split did not help on this campaign.
- Planner: `duplicate_events` 2/2 (round 5: 1/2). `late_arrival` 0/3 and `task_crash` 1/2 are
  unchanged.

Negative results: top-3 misses the 0.90 target by one fault and is one fault lower than the round-5
system; the narrow pass of selection step 1 (0.0048 of an allowed 0.005) was the warning.
Overlapping faults did not improve. `late_arrival` planning is still wrong on every fault.
`heldout6` has now been seen.

## Trial 18: round 7, protocol (2026-11-30)

Written before `tune7` is scored. Campaigns `tune7` (seed 1717, 26 incidents, combined rate 0.35)
and `heldout7` (seed 1919, 28 incidents, combined rate 0.35, all 14 kinds) were generated from
round-6 `main` (`e2ef5ea`) in a pinned worktree before any round-7 code was written. Development
used only the ten seen campaigns (`tune2r` to `heldout6`).

**Analysis (seen campaigns, round-6 system).**

- *Top-3 loss from folding (defect 20).* The two faults that lost their top-3 place to folding
  (`heldout6` volume drop, `tune2r` timestamp shift) were not moved into another incident: a noise
  alert of similar weight (1.6 against 2.4; 1.2 against 2.3) was folded into the fault's own small
  incident and outranked its cause. Of the 69 folds on the seen campaigns, none holds a fault's first
  matching alert. Bridge splitting gains two faults and loses two over the ten campaigns: in both
  losses the bridge alert went to the heavier but wrong group.
- *Late arrival (defect 19).* While records are held back, a late arrival and a partial volume drop
  look the same (row counts at 15–70 % of usual). Records that arrive late come in a burst, at 1.7
  to 3.5 times the usual count; no volume drop goes above 1.06.
- *Task crashes still blamed on shared compute.* 13 crashes ranked `infra:compute` first. A crashed
  task's retries hold the scheduler queue, so unrelated tasks alert on `finish_delay_s` alone and
  count as independent stress origins. Without tasks that only finished late, all 24 resource
  pressure incidents keep four origins; 11 of the 13 crashes fall to one.
- *Crash planning.* Once the crashed task ranks first, the planner monitors it (ingest and silver
  tasks resume from their checkpoints); a crash needs a retry or a rerun.

**Changes.**

- **H, grouping (candidate):** `fold_ratio`. A weak part folds only into a part at least three
  times heavier (`TRIAL18_FOLD_RATIO`).
- **I, planner:** `late_records`. A source hypothesis whose own tables show a row count at least
  1.5× usual (`LATE_BURST`), with every alert there a row count, repeated key or timing signal, is
  monitored.
- **J, ranker:** only `failed`, `attempts` and `duration_s` make a task a stress origin
  (`STRESS_ORIGIN_METRICS`).
- **K, planner:** an ingest or silver task whose final attempt failed is rerun, but only if every
  alert in the incident is what missing runs leave (run outcomes and durations, row counts,
  freshness rules, consumer lag, late rows: `only_missing_runs`); otherwise it is escalated.

I, J and K are part of the round-7 code. H is selected below.

**Development, detection and root cause (means over the ten seen campaigns, J in place).**

| Candidate | Min recall | Recall | Precision | False inc/day | Top-1 | Top-3 |
|---|---|---|---|---|---|---|
| round-5 grouping (`_dg`) | 0.939 | 0.975 | 0.870 | 0.53 | 0.778 | 0.955 |
| round-6 primary (`_br_fw_c1.25`) | 0.923 | 0.969 | 0.877 | 0.36 | 0.788 | 0.946 |
| H without bridges (`_fw3_c1.25`) | 0.923 | 0.969 | 0.878 | 0.35 | 0.783 | 0.953 |
| H with bridges (`_br_fw3_c1.25`) | 0.923 | 0.969 | 0.878 | 0.37 | 0.788 | 0.953 |

**Development, rule planner (round-6 grouping; correct decisions / unwarranted changes).**

| Campaign | Round-6 planner and ranker | I + J + K |
|---|---|---|
| `tune2r` | 23 / 0 | 23 / 0 |
| `heldout2r` | 31 / 0 | 32 / 0 |
| `tune3` | 22 / 0 | 22 / 0 |
| `heldout3` | 28 / 1 | 29 / 1 |
| `tune4` | 22 / 0 | 24 / 0 |
| `heldout4` | 29 / 0 | 29 / 0 |
| `tune5` | 21 / 0 | 23 / 0 |
| `heldout5` | 32 / 0 | 32 / 1 |
| `tune6` | 24 / 1 | 25 / 1 |
| `heldout6` | 31 / 0 | 33 / 0 |
| Total (318 faults) | 263 / 2 | 272 / 3 |

The extra unwarranted change is a `heldout5` value drift whose first alert fell in an incident
showing only a crash cascade. J alone (without K) loses three decisions: the crashed task is
monitored, and three data faults that sat in crash incidents were escalated only because compute
ranked first. K without the guard made four unwarranted changes.

**Selection rule, fixed now** (`scripts/select_trial18.py`), over the ten seen campaigns and
`tune7`:

1. Eligible: recall ≥ 0.90 on every campaign, and mean false incidents per day at most 0.02 above
   the round-6 primary's.
2. Highest mean top-3; candidates within 0.002 of the best are tied, and the tie goes to the lowest
   mean false incidents per day.

The choice is frozen in `PRIMARY_GROUPING` and committed before `heldout7` is scored. A dry run on
the seen campaigns selects H without bridges (`_fw3_c1.25`).

**`heldout7` is scored once**, round-7 system against the round-6 system from the pinned worktree.
Targets: recall ≥ 0.90, alert precision ≥ 0.85, top-3 ≥ 0.90. Round 7 succeeds on top-3 if it is
also no lower than the round-6 system's. Also reported: false incidents per day, top-1, overlapping
top-3, and the rule planner (valid rate above always-escalate and above the round-6 system, no more
unwarranted changes than the round-6 system).

### Trial 18: selection (2026-12-01, before `heldout7` was scored)

`tune7` (33 faults in the evaluation window) was scored once with every configuration and the rule
was run over the ten seen campaigns plus `tune7` (11 campaigns):

| Candidate | Min recall | Recall | Precision | False inc/day | Top-1 | Top-3 |
|---|---|---|---|---|---|---|
| round 6 (`_br_fw_c1.25`) | 0.923 | 0.969 | 0.868 | 0.350 | 0.782 | 0.939 |
| `_fw3_c1.25` | 0.923 | 0.969 | 0.869 | 0.338 | 0.777 | 0.946 |
| `_br_fw3_c1.25` | 0.923 | 0.969 | 0.869 | 0.358 | 0.782 | 0.946 |

All three are eligible. The two fold-ratio candidates tie on top-3 (0.946) and the tie goes to the
lower false incident rate: **`_fw3_c1.25`**, frozen as `PRIMARY_GROUPING = Grouping(directed=True,
fold_weak=True, fold_ratio=3.0, corroborate=1.25)`. On `tune7` alone the three candidates have the
same recall (0.97), top-1 (0.72) and top-3 (0.875); `_fw3_c1.25` has the fewest false incidents
(0.23 vs 0.27 per day). `tune7` top-3 of 0.875 is below the 0.90 target before `heldout7` is seen.

### Trial 18: `heldout7` results (2026-12-01, scored once)

`heldout7` has 35 faults (21 single, 14 in overlapping pairs) and all 14 kinds. The round-7 system
(`8045774`) and the round-6 system (pinned worktree at `e2ef5ea`) were scored on it once.

| Metric | Target | Round-7 system | Round-6 system | Met? |
|---|---|---|---|---|
| Detection recall | ≥ 0.90 | 1.00 (35 of 35) | 1.00 | Yes |
| Alert precision | ≥ 0.85 | 0.873 | 0.873 | Yes |
| False incidents per day | — | 0.41 | 0.41 | |
| Top-3 root cause | ≥ 0.90 and no lower than round 6 | 0.94 [0.86, 1.00] | 0.94 | Yes |
| Top-3, single / overlapping faults | — | 1.00 / 0.86 | 1.00 / 0.86 | |
| Top-1 root cause | — | 0.77 [0.63, 0.89] | 0.74 | |
| Recovery decisions valid (rule planner) | above always-escalate (0.69) and round 6 | 0.89 | 0.86 | Yes |
| Unwarranted changes (rule planner) | no more than round 6 | 0 | 0 | Yes |

Negative results and caveats:

1. **The grouping change made no difference on `heldout7`.** Both systems have the same recall,
   precision, false incidents and top-3. Top-3 meets the target here because this campaign is
   easier, not because of round 7: the round-6 system scores 0.94 on it too.
2. Each gain is one fault: top-1 0.74 → 0.77 (the ranker change), planner 0.86 → 0.89 (one late
   arrival now monitored). With 35 faults, one fault is 0.03, inside the noise.
3. `late_arrival` is still wrong on 2 of 3 faults. Most late data has no catch-up burst inside the
   incident, so the planner cannot tell it from a partial volume drop.
4. One `task_crash` is escalated instead of rerun : other alerts in its
   incident block the rerun rule. The round-6 system also gets one crash wrong (it monitors it).
5. Overlapping faults: 12 of 14 in the top 3 (0.86); the round-6 system scores the same.
6. False incidents are 0.41 per day for both systems, higher than on `heldout6` (0.37).

## Trial 19: round 8, protocol (2026-12-01)

Prompted by the first stress run (`s1`, `scripts/run_scenarios.py`) and by the round-7 misses. The
stress run is a reporting set: nothing below was tuned on it, and every change is checked on new
campaigns (`tune8`, `heldout8a`, `heldout8b`) and on a fresh stress seed (`s2`).

**What the stress run showed (first six scenarios, 18-20 faults each):**

- The planner escalated crashed tasks in 5 of 6 scenarios.
- Late-arriving data was escalated in 5 of 6.
- With weekly 3x rushes and a monthly 5x sale, alert precision fell to 0.45: 363 of 420 false
  alerts were volume metrics during or just after a sale.

**Diagnosis on seen campaigns:**

1. **Crashes.** The run after a crash reads hours of records in one batch. Keys that normally fall
   into separate batches repeat inside it, so `duplicates_merged` rises and the bronze distinct
   ratio falls. `only_missing_runs` read that as changed data and escalated (for example the
   `heldout7` `silver_shipments` crash).
2. **Late data.** A `late_arrival` delays a fraction of records by 4-12 hours, so they return at
   1.4-1.9x the usual rate, spread over hours and often after the incident has closed. At the
   incident's end, held-back and lost records look the same. Measured on the twelve seen campaigns
   (records polled from the source):

   - net records above the usual level, from the incident's end to 18 h after its start, as a
     fraction of the deficit;
   - late arrivals with a deficit of at least an hour's volume: 12 of 14 reach 0.5;
   - volume drops: 11 of 13 stay below 0.5.

**Changes:**

- **L (`CATCH_UP`).** When a crashed ingest or silver task is judged, a repeated key (falling
  distinct ratio, merged duplicates) counts as a missed run if it sits in a batch larger than usual
  on the same table and hour. A wider variant that also ignored alerts outside the task's lineage
  (`CRASH_SCOPE`) was rejected in development: +9 correct, +6 unwarranted changes, all in
  incidents where a crash shared an incident with another fault.
- **M (`RECHECK`).** If the top hypothesis is a source and its tables show only row counts and
  timing signals with fewer records than usual, the planner re-checks 18 h after the incident
  started. It monitors if at least half the missing records have arrived, and escalates otherwise.
  The wait is a real cost: volume drops are escalated up to 18 h later. `evaluate-recovery` reports
  every waited decision (`recheck_wait_hours`).
- **N (calendar).** An operator can declare planned traffic events (`calendar.json` in the data
  directory). Volume series are divided by the declared traffic level during an event and for the
  hour after. Campaigns without a calendar are unchanged. Stress campaigns with sales peaks now
  declare them; `sales_peaks_undeclared` keeps the old case. On the `s1` sales-peak campaign (a
  reporting set, so this is not evidence), false alerts fall from 420 to 69.

**Development (rule planner, 12 seen campaigns, against the round-7 planner):**

| Change | Gains | Losses | Added unwarranted changes |
|---|---|---|---|
| L (`CATCH_UP`) | 3 | 1 | +1 (`heldout4`: a slowdown in the same incident as a crash) |
| L wide (`CATCH_UP` + `CRASH_SCOPE`) | 9 | 0 | +6 |
| M (`RECHECK`) | 12 (late arrivals) | 2 (volume drops left to monitor) | 0 |

M waited 11-18 h on 32 decisions over the 12 campaigns.

**Rejected before `tune8`: O (ranker, relative input strength).** The first stress run planned
`bad_transformation` correctly on 10 of 17 faults; on the seen campaigns, all 5 misses blamed the
source because its bronze table carried a faint alert. O counted an input as abnormal only if its
strongest alert reached half the strength of the task's output. On the 12 seen campaigns it fixed
none of the five and cost 20 top-1 places (top-3: one). Source faults such as invalid values and
duplicates show more strongly on silver than on bronze, because validation and the merge amplify
them. O is not part of round 8.

**Selection rule, fixed now** (`scripts/select_trial19.py`), over the 12 seen campaigns and
`tune8`. Each change is judged on its own against the round-7 planner:

1. Count gains (wrong to correct), losses (correct to not correct) and added unwarranted changes.
2. Adopt it if gains - losses > 0 and gains - losses >= 2 x added unwarranted changes.

The dry run on the seen campaigns adopts both. Detection is unchanged in round 8: the round-7
primary stays.

**`heldout8a` and `heldout8b` are scored once**, pooled (about twice the usual held-out size), with
the round-8 system against the round-7 system from a pinned worktree (`fab72cb`). Targets:

- recall ≥ 0.90, alert precision ≥ 0.85, top-3 ≥ 0.90 (detection is unchanged, so these test
  round 7 again on new faults);
- rule planner above always-escalate and above the round-7 system, with no more than one
  unwarranted change above it;
- also reported: `late_arrival` and `task_crash` decisions, and the waits M adds.

### Trial 19: selection (2026-12-01, before `heldout8a`/`heldout8b` were scored)

`tune8` (35 faults, 18 in overlapping pairs) was scored once. Detection is the unchanged round-7
primary: recall 1.00, alert precision 0.936, 0.23 false incidents per day, top-1 0.66, top-3 0.83
(below 0.90 on the tuning set, before any held-out campaign is seen).

On `tune8` neither planner change moves a decision. The round-7 planner, L and M all score 32
correct, 2 wrong and 1 unwarranted change; M waits on two decisions (16 h and 12 h), and both end as
the round-7 planner decided. The rule over the 12 seen campaigns and `tune8`:

| Change | Gains | Losses | Net | Added unwarranted | Decision |
|---|---|---|---|---|---|
| L (`CATCH_UP`) | 3 | 1 | +2 | +1 | adopt (2 ≥ 2 × 1) |
| M (`RECHECK`) | 12 | 2 | +10 | 0 | adopt |

Both are on in the round-8 code (`CATCH_UP = True`, `RECHECK = True`, `CRASH_SCOPE = False`). L
passes with no margin.

### Trial 19: `heldout8a` + `heldout8b` results (2026-12-01, scored once)

Two held-out campaigns, pooled: 73 faults (39 and 34; 34 in overlapping pairs), all 14 kinds. The
round-8 system (`0c10cea`) and the round-7 system (pinned worktree at `fab72cb`) were each scored
once.

| Metric | Target | Round-8 system | Round-7 system | Met? |
|---|---|---|---|---|
| Detection recall | ≥ 0.90 | 0.97 (71 of 73) | 0.97 | Yes |
| Alert precision | ≥ 0.85 | 0.862 (8a 0.847, 8b 0.873) | 0.862 | Yes |
| False incidents per day | — | 0.46 | 0.46 | |
| Top-3 root cause | ≥ 0.90 | 0.96 (8a 0.97, 8b 0.94) | 0.96 | Yes |
| Top-3, single / overlapping faults | — | 1.00 (37) / 0.91 (34) | 1.00 / 0.91 | |
| Top-1 root cause | — | 0.77 | 0.77 | |
| Recovery decisions valid (rule planner) | above always-escalate (0.70) and round 7 | 0.89 (65 of 73) | 0.86 (63 of 73) | Yes |
| Unwarranted changes (rule planner) | at most round 7 + 1 | 0 | 0 | Yes |

Negative results and caveats:

1. **The gain is two decisions out of 73**, both late arrivals that the re-check (M) now
   monitors. `late_arrival` is right on 4 of 6, against 2 of 6.
2. **The crash fix (L) changed nothing here.** One crash is still escalated because its
   incident also shows changed values (`silver_shipments`). The other is blamed on its source.
3. **M's cost:** five decisions waited 12-18 h past the incident's end before being made. Volume
   drops in that path are escalated that much later.
4. **Detection is unchanged from round 7,** so the detection targets are a second test of the
   round-7 system on new faults. It passes them here, while the `s1` stress run (top-3 0.83 at
   baseline) and `tune8` (0.83) both fell short. Top-3 swings by ±0.06 between campaigns of about
   35 faults.
5. Alert precision on `heldout8a` alone is 0.847, under 0.85; the pooled figure meets the target.

## Trial 20: round 9, protocol (2026-12-01)

**Motivation.** In the `s1` stress run, top-3 on 1-2 h faults was 0.70. Diagnosed on `s1`
(a reporting set, so diagnosis only): 3 of the 6 short-fault misses are data faults
(`category_shift`, `schema_drift`, `bad_transformation`) inside an incident with resource pressure.
Shared compute correctly ranks first. Every task retries and runs long, so the tasks rank next, and
the data fault falls to rank 4. A short fault leaves too few data-shape alerts to outweigh them.

**Change P (`EXPLAIN_AWAY_INFRA`, ranker).** When shared compute ranks first, places 2 and 3 go to
the best candidates on the alerts compute does not explain: everything except task run outcomes and
latency. Top-1 cannot change.

**Development, 15 seen campaigns (481 detected faults):**

- 5 faults enter the top 3, none leave it, top-1 unchanged;
- the five: `late_arrival` (`heldout4`), `stuck_partition` (`heldout5`), `category_shift`
  (`tune6`), `volume_drop` (`heldout6`), `value_drift` (`heldout8b`);
- unit test `tests/unit/rca/test_ranking.py` fails without the change.

The rule planner reads only the first hypothesis, so its decisions cannot change.

**Selection rule, fixed now** (`scripts/select_trial20.py`). Over the 15 seen campaigns and
`tune9`, adopt P if more faults enter the top 3 than leave it and no top-1 result changes. The dry
run on the seen campaigns adopts it.

**Held-out:** `heldout9a` and `heldout9b`, generated from main `73f569c` before any round-9 change,
are scored once, pooled, against the round-8 system. Targets:

- recall ≥ 0.90, alert precision ≥ 0.85;
- top-3 ≥ 0.90 and no lower than the round-8 system;
- overlapping top-3 reported;
- planner unchanged from round 8 by construction (reported).

A stress run on a fresh seed follows, to check short faults.

**Selection (`tune9`, scored once, 2026-12-01).** `tune9` (seed 2727, 37 faults, 35 detected) adds
one entry and no exits: a `category_shift` on `topic:shipments` moves from rank 10 to rank 2. Top-1
is 22/35 with and without the change; top-3 goes from 32 to 33.

`python scripts/select_trial20.py docs/benchmarks/results <15 seen campaigns> tune9`:
516 detected faults: 6 enter the top 3, 0 leave it, 0 top-1 changes, so the rule **adopts** P.
`EXPLAIN_AWAY_INFRA = True` is frozen for the held-out scoring.

`tune9` detection with the unchanged primary configuration: recall 0.946, alert precision 0.902,
0.39 false incidents a day.


**Held-out (`heldout9a` + `heldout9b`, scored once, 2026-12-01), round-9 against round-8 system:**
76 faults, 72 detected by both. Recall 0.947, alert precision 0.898, 0.32 false incidents a day
(unchanged). Top-3 0.917 against 0.903 (one overlapping fault on `heldout9a` enters); overlapping
top-3 0.872 against 0.846; single-fault top-3 0.970 for both; top-1 0.750 for both. Rule planner
0.803 for both (always-escalate 0.671), one unwarranted change for both. Every target is met.
`heldout9b` alone has top-3 0.89. Results: `docs/benchmarks/results/heldout9{a,b}.json` (round 9),
`heldout9{a,b}-round8.json`, `recovery-heldout9{a,b}[-round8].json`.

## Trial 21: round 10, protocol (2026-12-01)

**Motivation.** The current rule planner, run on all 18 seen campaigns (607 faults), is correct on
530. The largest group of misses is crashed tasks escalated with "data values changed too" (10).
Diagnosis (seen campaigns only): in almost every case the changed values sit outside the crashed
task's lineage. They come from a second, unrelated fault folded into the same incident (for example
payments rows dead-lettered during an `ingest_inventory` crash). The round-9 unwarranted change on
`heldout9b` has the same cause the other way round: a correct rollback for one fault, while a
co-occurring fault on another source got no action. Trial 19's `CRASH_SCOPE` judged only the
task's lineage, but simply ignored the rest: +9 correct, +6 unwarranted, rejected.

**Change Q (`SPLIT_REMAINDER`, rule planner).** A repair plan for a task (a crash rerun, a gold
rerun, a silver rebuild) also escalates every alert outside that task's lineage, with the entities
named. A crashed task is rerun when its own lineage shows only missed runs, whatever else the
incident holds. Incidents with nothing outside the lineage get exactly the round-9 plan.

**Scoring change S (`recovery_eval.plan_actions`).** Through round 9 a plan was labelled by its most
invasive step only, so a plan that repairs and escalates could only count as the repair. With S,
its escalate step also counts as an escalation. Plans without both kinds of step score exactly as
before. None of the round-9 planner's 588 plans on the 18 seen campaigns mixes the two, so S changes none of its outcomes. Every row
also records `outcome_strict` (the old labelling), and every summary `outcomes_strict` and
`split_plans`, so both scorings are reported from here on.

**Development, 18 seen campaigns (607 faults), round-9 planner against Q:**

- composite scoring: correct 530 → 546 (+16), unwarranted changes 6 → 3;
- strict scoring: correct +7, unwarranted +6 (the rerun counted against the co-occurring fault);
- 39 repair plans also escalate something: added human work, reported as `split_plans`;
- one decision gets worse: `heldout5-009` (re-sent payments, valid `none`) now sees an
  `ingest_orders` rerun in its incident and is scored unwarranted;
- unit test `test_a_repair_escalates_alerts_outside_the_repaired_task_lineage` fails without Q/S.

Per-fault outcomes: `docs/benchmarks/results/recovery-<camp>-trial21.json` (`base`, `q`,
`q_strict`).

**Selection rule, fixed now** (`scripts/select_trial21.py`). Over the 18 seen campaigns and
`tune10`, adopt Q if net correct decisions (composite) > 0 and the added unwarranted changes are at
most half the net. The dry run on the seen campaigns adopts it. Strict figures are reported but do
not decide.

**Held-out:** `heldout10a` and `heldout10b`, generated from main `dfd3a4b` before any round-10
change, scored once, pooled, against the round-9 system. Targets: detection and RCA unchanged by
construction (reported); rule planner above always-escalate and above the round-9 planner under
composite scoring; unwarranted changes at most round 9's + 1; strict scoring and `split_plans`
reported.

## Trial 21: selection on `tune10` (2026-12-01)

`tune10` (seed 3333, 34 faults, generated from `dfd3a4b`) was scored once with the round-9 planner
and with Q (`docs/benchmarks/results/recovery-tune10-trial21.json`):

- `tune10` alone: correct 33 → 33, unwarranted 0 → 0. Q splits one plan there and changes no
  outcome; the one miss (`tune10-022-late_arrival`, escalated) is wrong under both.
- `python scripts/select_trial21.py docs/benchmarks/results <18 seen> tune10`: 641 faults, correct
  563 → 579 (net +16), unwarranted 6 → 3 (−3) → **ADOPT**.
- Strict scoring (not deciding): net +7, unwarranted +6.

`tune10` adds no evidence either way: the gain rests on the 18 seen campaigns the change was built
on. The held-out pair is the real test. `SPLIT_REMAINDER = True` stays; this commit freezes the
round-10 system before `heldout10a` and `heldout10b` are scored.

## Trial 21: held-out result (2026-12-01)

`heldout10a` (seed 3535) and `heldout10b` (seed 3737), generated from `dfd3a4b` before any round-10
code, scored once with the frozen round-10 system (`1b3ec71`) and the round-9 system (worktree at
`dfd3a4b`). 75 faults, 38 in overlapping groups, all 14 kinds in each campaign.

| | Round 10 | Round 9 | Target | Met? |
|---|---|---|---|---|
| Recall | 0.987 (74 of 75) | 0.987 | unchanged | Yes |
| Alert precision | 0.846 (10a 0.839, 10b 0.852) | 0.846 | unchanged (general target ≥ 0.85) | Unchanged; **0.85 missed** |
| Top-3 (single / overlapping) | 0.959 (1.00 / 0.92) | 0.959 | unchanged | Yes |
| Rule planner, composite | 0.907 (68 of 75) | 0.893 (67) | above always-escalate (0.707) and round 9 | Yes |
| Unwarranted changes, composite | 0 | 1 | at most round 9 + 1 | Yes |
| Rule planner, strict | 67 correct, 1 unwarranted | 67, 1 | reported | no change |
| `split_plans` | 5 | 0 | reported | |

Every target set for round 10 is met. Read plainly:

- **The one gained decision exists only under scoring change S.** `heldout10a-008-stuck_partition`
  shares an incident with `heldout10a-008b-bad_transformation`. Round 9 rolls back the table and
  reruns, right for 008b and unwarranted for 008; round 10 makes the same repair and escalates the
  rest, which S credits for 008. Under the round-9 scoring, round 10 and round 9 are identical
  here (67 correct, 1 unwarranted).
- Five plans split (repair + escalate); four of them were already correct, so on this pair the
  change mostly adds escalations for people to read.
- The planner misses 7: three `late_arrival` (escalated or missed where no action or a downstream
  rerun was right), two `volume_drop` monitored where escalation was needed, one
  `duplicate_events` escalated, one `bad_transformation` escalated.
- Alert precision 0.846 is below the 0.85 general target. Detection is round 7's, unchanged since;
  `heldout8a` alone (0.847) and `heldout9b` alone (0.864) were near the line before.

## Trial 22: round 11, protocol (2026-12-01)

**Motivation.** On `heldout10a` + `heldout10b` pooled alert precision was 0.846, under the 0.85
target. Over all 21 seen campaigns (716 faults) the primary detector raises 15,900 alerts, 2,100 of
them false. By family, the worst are batch quantiles: `profile.p50` (343 false of 596) and
`profile.p95` (162 of 410). Two series give 437 of those 505: `profile.p50.delta` on inventory
(bronze and silver, 284 false, 26 true) and `profile.p95.quantity` on orders (153 false, 51 true).
Both are order statistics of small whole numbers: the inventory median is exactly −1 in 417 of 504
calibration hours of `tune9`, the orders p95 quantity exactly 3 in 440. After two quiet days the
48-hour rolling deviation is zero, the scale falls to the series floor, and one ordinary step
(−1 → −2) scores as a large outlier.

**Change D (`STEP_FLOOR`, detection).** For a batch quantile (`profile.p50.*`, `profile.p95.*`)
whose calibration hours repeat the previous hour's value at least half the time, the scale floor is
at least the median non-zero hour-to-hour change in calibration (`detectors.step_floor`). One
ordinary step then scores about 1; a real change still scores far above. Every other series, and
quantiles that move every hour, are unchanged. Unit tests:
`test_step_floor_applies_only_to_stepped_batch_quantiles`,
`test_one_ordinary_step_after_a_quiet_spell_is_not_an_outlier`.

**Development, 21 seen campaigns (716 faults), primary detector without and with D:**

| | Without | With D |
|---|---|---|
| Faults detected | 696 | 697 |
| Alert precision (pooled) | 0.876 | 0.894 |
| False incidents | 495 | 377 |
| Cause ranked first / in top 3 | 527 / 658 | 526 / 660 |

Precision rises on every one of the 21 campaigns (smallest gains `heldout10a` 0.839 → 0.846,
`tune7` 0.780 → 0.787). Per-campaign figures:
`docs/benchmarks/results/detect-<camp>-trial22.json` (`base`, `step`).

**Selection rule, fixed now** (`scripts/select_trial22.py`). Pooled over the 21 seen campaigns and
`tune11`, adopt D if alert precision rises, at most one fault fewer is detected, at most one
detected fault fewer has its cause in the top 3, and false incidents do not rise. The dry run on the
seen campaigns adopts it.

**Held-out:** `heldout11a` and `heldout11b`, generated from main `4f05d05` before any round-11
change, scored once, pooled, against the round-10 system. Targets: alert precision ≥ 0.85 and above
round 10; recall ≥ 0.90 and at most one fault below round 10; top-3 ≥ 0.90 and at most one fault
below round 10; false incidents per day not above round 10. The planner reads the alerts, so its
decisions can change: rule planner above always-escalate, unwarranted changes at most round 10's
+ 1, composite and strict scoring both reported.

### Trial 22: tune11 selection (2026-12-01)

`tune11` (39 faults, seed 4141, generated from `4f05d05`) scored once with D off and on.

| | Without D | With D |
|---|---|---|
| tune11 alone: detected / precision / false incidents / top-1 / top-3 | 37 / 0.871 / 33 / 26 / 33 | 37 / 0.909 / 19 / 27 / 33 |
| Pooled 22 campaigns (755 faults): detected | 733 | 734 |
| Pooled: alert precision | 0.876 | 0.895 |
| Pooled: false incidents | 528 | 396 |
| Pooled: cause ranked first / in top 3 | 553 / 691 | 553 / 693 |

Rule result: **ADOPT**. `STEP_FLOOR = True` is frozen as round 11; held-out is scored next, once.

### Trial 22: held-out result (2026-12-02)

`heldout11a` (seed 4343, 36 faults) and `heldout11b` (seed 4545, 37 faults), generated from
`4f05d05`, scored once: round 11 from `15a6095`, round 10 from a worktree at `4f05d05`.
(A first scoring attempt on 2026-12-01 was stopped by Claude Code for low memory within a minute,
before any result was written; the rerun ran two jobs at a time.)

| | Round 11 | Round 10 | Target | Met |
|---|---|---|---|---|
| Alert precision | 0.920 | 0.897 | ≥ 0.85 and above round 10 | Yes |
| Recall | 0.986 (72/73) | 0.986 | ≥ 0.90, ≤ 1 fault below | Yes |
| Top-3 | 0.931 (67/72) | 0.944 (68) | ≥ 0.90, ≤ 1 fault below | Yes, at the limit |
| False incidents per day | 0.27 | 0.38 | not above round 10 | Yes |
| Planner composite / always-escalate | 0.877 / 0.726 | 0.890 | above always-escalate | Yes |
| Unwarranted (composite) | 2 | 2 | ≤ round 10 + 1 | Yes |
| Strict correct / unwarranted | 63 / 3 | 64 / 3 | reported | |

All targets met; D is merged. Negatives: top-3 loses one overlapping fault; the planner loses one
decision (`heldout11a-002-duplicate_events`, none → escalate). Results:
`docs/benchmarks/results/heldout11{a,b}.json`, `-round10.json`, `recovery-heldout11{a,b}*.json`.

## Trial 23: round 12, protocol (2026-12-03)

**Motivation.** Over the 21 seen campaigns the orphan rules are mostly false:
`rule.shipments_have_orders` 47 false of 47, `rule.payments_have_orders` 99 of 122. Most come
within a day of a real fault and repeat a problem already reported upstream of the orders table
(its raw table or its ingest and build tasks) while `silver.orders` itself stayed quiet, so the
trial 15 inhibition, which only looks at `silver.orders`, keeps them.

**Change I (`INHIBIT_PARENT_UPSTREAM`).** A referential rule lists `parent_sources`, the nodes
upstream of its parent table (`bronze.orders_raw`, `task:ingest_orders`, `task:silver_orders`). An
alert on any of them within the rule's look-back inhibits a later orphan alert, as an alert on the
parent table already did. An orphan alert with nothing upstream before it still fires. The rule's
measured values do not change, so the change can be scored on existing campaigns. Unit test:
`test_an_alert_upstream_of_the_parent_also_inhibits_orphan_alerts`.

Also tried, and rejected before any code: inhibiting freshness alerts after an alert on the same
table in the previous day. On the seen alert dumps it would drop 151 true alerts to remove 38 false.

**Development, 22 seen campaigns (21 + `tune11`, 755 faults), round 11 primary without and with I:**

| | Round 11 | With I |
|---|---|---|
| Faults detected | 734 | 734 |
| Alert precision (pooled) | 0.895 | 0.900 |
| Alerts | 15,814 | 15,686 |
| False incidents | 396 | 377 |
| Cause ranked first / in top 3 | 553 / 693 | 553 / 693 |

Precision rises on 12 campaigns, is unchanged on 8 and falls slightly on two (`tune3` 0.857 →
0.855, 7 alerts removed, 1 of them true; `heldout10b` 0.8785 → 0.8778, 4 removed, 1 true). A sanity run of the code with I off reproduces round 11 on `tune8`
exactly. Per-campaign figures: `docs/benchmarks/results/detect-<camp>-trial23.json` (`base`, `inh`).

**Selection rule, fixed now** (`scripts/select_trial23.py`, the trial 22 rule). Pooled over the 22
seen campaigns and `tune12`, adopt I if alert precision rises, at most one fault fewer is detected,
at most one detected fault fewer has its cause in the top 3, and false incidents do not rise. The dry
run on the seen campaigns adopts it.

**Held-out:** `heldout12a` (seed 5353) and `heldout12b` (seed 5555), with `tune12` (seed 5151),
generated from main `d0d8d34` before any round-12 change, scored once, pooled, against the round-11
system. Targets: alert precision ≥ 0.85 and above round 11; recall ≥ 0.90 and at most one fault
below round 11; top-3 ≥ 0.90 and at most one fault below round 11; false incidents per day not
above round 11. Rule planner above always-escalate, unwarranted changes at most round 11's + 1,
composite and strict scoring both reported.

### Trial 23: tune12 selection (2026-12-03)

`tune12` (35 faults, seed 5151, generated from `d0d8d34`) scored once with I off and on.

| | Without I | With I |
|---|---|---|
| tune12 alone: detected / precision / false incidents / top-1 / top-3 | 34 / 0.927 / 15 / 28 / 32 | 34 / 0.934 / 15 / 28 / 32 |
| Pooled 23 campaigns (790 faults): detected | 768 | 768 |
| Pooled: alert precision | 0.896 | 0.902 |
| Pooled: false incidents | 411 | 392 |
| Pooled: cause ranked first / in top 3 | 581 / 725 | 581 / 725 |

Rule result: **ADOPT**. `INHIBIT_PARENT_UPSTREAM = True` is frozen as round 12; held-out is scored
next, once.

### Trial 23: held-out result (2026-12-03)

`heldout12a` (seed 5353, 34 faults) and `heldout12b` (seed 5555, 31 faults), generated from
`d0d8d34`, scored once: round 12 from `29cd078`, round 11 from main `d0d8d34`.

| | Round 12 | Round 11 | Target | Met |
|---|---|---|---|---|
| Alert precision | 0.894 (1,326 of 1,483) | 0.892 (1,328 of 1,488) | ≥ 0.85 and above round 11 | Yes, barely |
| Recall | 0.969 (63/65) | 0.969 | ≥ 0.90, ≤ 1 fault below | Yes |
| Top-3 | 0.905 (57/63) | 0.905 | ≥ 0.90, ≤ 1 fault below | Yes |
| False incidents per day | 0.27 | 0.28 | not above round 11 | Yes |
| Planner composite / always-escalate | 0.877 / 0.692 | 0.862 | above always-escalate | Yes |
| Unwarranted (composite) | 1 | 1 | ≤ round 11 + 1 | Yes |
| Strict correct / unwarranted | 57 / 1 | 56 / 1 | reported | |

All targets met; I is merged. The effect on these faults is small: I removed 5 alerts, all on
`heldout12a`, and 2 of the 5 were true (none was a fault's only alert). `heldout12b` is unchanged.
The planner gains `heldout12a-002-duplicate_events` (escalate → none), as alerts changed.
Results: `docs/benchmarks/results/heldout12{a,b}.json`, `-round11.json`, `recovery-heldout12{a,b}*.json`.

## Trial 24: round 13, protocol (2026-12-03)

**Motivation.** Over the seen campaigns the rule planner gets 31 of 48 late arrivals right, and the
misses are almost all escalations. Several come from incidents shorter than the shortfall: the
alerts cover an hour while the source sends too little for several. The trial 19 re-check measures
the deficit only while the incident lasts, finds less than an hour's usual volume missing, gives no
verdict, and the planner escalates.

**Change E (`EXTEND_SHORTFALL`).** `returned_fraction` keeps counting the deficit past the
incident's end for as long as the hourly counts stay below usual, and counts the return from there.
Everything else in the re-check (18 hours from the incident's start, monitor if at least half came
back) is unchanged. Detection and root cause are untouched, so only recovery decisions can change.
Unit test: `test_a_shortfall_that_outlasts_its_incident_is_counted_until_the_counts_recover`.

**Development, 27 seen campaigns (928 faults), round-12 planner without and with E:**

| | Round 12 | With E |
|---|---|---|
| Correct (composite) | 835 | 838 |
| Unwarranted changes (composite) | 6 | 6 |
| Correct / unwarranted (strict) | 822 / 19 | 825 / 19 |

Five decisions change, all from escalate to monitor (`none`): four late arrivals become right
(`heldout2-026`, `tune4-018`, `tune5-003`, `heldout6-019`) and one volume drop becomes wrong
(`heldout5-017`, whose counts came back above usual after the drop). Per-fault rows:
`docs/benchmarks/results/recovery-<camp>-trial24.json`.

**Selection rule, fixed now** (`scripts/select_trial24.py`). Pooled over the 27 seen campaigns and
`tune13`, adopt E if composite correct decisions rise, composite unwarranted changes do not rise,
strict correct decisions do not fall and strict unwarranted changes do not rise. The dry run on the
seen campaigns adopts it.

**Held-out:** `heldout13a` (seed 6363) and `heldout13b` (seed 6565), with `tune13` (seed 6161),
generated from main `65484f0` before any round-13 change, scored once, pooled, against the round-12
system. Targets: rule planner (composite) at least round 12 and above always-escalate; unwarranted
changes at most round 12's; strict scoring reported. Detection is unchanged by construction; its
figures are reported against the standing targets (recall, top-3 ≥ 0.90, precision ≥ 0.85).

### Trial 24: tune13 selection (2026-12-03)

`tune13` (33 faults, seed 6161, generated from `65484f0`) scored once with E off and on.

| | Without E | With E |
|---|---|---|
| tune13 alone: correct / unwarranted (composite) | 29 / 0 | 30 / 0 |
| tune13 alone: correct / unwarranted (strict) | 28 / 1 | 29 / 1 |
| Pooled 28 campaigns (961 faults): correct / unwarranted (composite) | 864 / 6 | 868 / 6 |
| Pooled: correct / unwarranted (strict) | 850 / 20 | 854 / 20 |

The one `tune13` change is `tune13-015-late_arrival`, escalate to monitor (right). Rule result:
**ADOPT**. `EXTEND_SHORTFALL = True` is frozen as round 13; held-out is scored next, once.

### Trial 24: held-out result (2026-12-03)

`heldout13a` + `heldout13b` (77 faults, 42 in overlapping groups) scored once, round-13 system
(`53ead90`) against round 12 (`65484f0`).

| | Round 13 (E on) | Round 12 |
|---|---|---|
| Rule planner correct (composite) | 70 of 77 (0.909) | 70 of 77 (0.909) |
| Unwarranted changes (composite) | 0 | 0 |
| Correct / unwarranted (strict) | 68 / 2 | 68 / 2 |
| Always escalate | 0.701 | 0.701 |
| Detection: recall / precision / false incidents per day | 0.974 / 0.877 / 0.37 | same |
| Root cause: top-1 / top-3 (single 33, overlapping 42) | 0.68 / 0.933 (1.00 / 0.88) | same |

Targets met (planner at least round 12 and above always-escalate, unwarranted not above round 12),
but **E changed no held-out decision**. It is live: the measured return on three late arrivals that
were already right moved (190% vs 212%, 97% vs 89%, 54% vs 50%). Late arrivals are 4 of 6 right on
these faults: `heldout13a-027` is not detected, and `heldout13b-016` overlaps a bad transformation
(`heldout13b-016b`) whose changed values put both in one incident, so the shortfall check never
applies and the planner escalates. E's evidence is the development and tuning gain (864 → 868 of
961), not this held-out pair.

## Trials 25 and 26: round 14, protocol (2026-12-03)

Round 14 tests two independent changes, developed in parallel on separate branches against the
round-13 system (`2cf2dc3`) and judged separately by rules fixed before `tune14` is scored. The
held-out campaigns `heldout14a` (seed 7373) and `heldout14b` (seed 7575), with `tune14` (seed 7171),
were generated from main `2cf2dc3` before any round-14 change. Development used the 30 seen
campaigns: the 28 earlier ones and `heldout13a`/`heldout13b`, scored once in round 13 (1,038 faults).

### Trial 25: evidence ranker, input symptoms on the inputs

**Motivation.** Bad source records alert only on the silver table, on metrics that describe what the
silver task read: rows it quarantined, old event times (freshness rules), late rows, partitions
touched, duplicates merged. The topic, the ingest task and the silver task cover these alerts
equally; the silver task wins on specificity and its "inputs normal" bonus, and the topic scores
low because its bronze table shows nothing. On the seen campaigns timestamp shifts were ranked first
2 times in 67 and invalid values 20 times in 77.

**Change R (`RELOCATE_INPUT_SYMPTOMS`, `rca/ranking.py`).** When the producing task has no failure,
retry or latency alert and its table's committed values did not move, the ranker places these
input-describing alerts on the task's input tables before scoring. Volume metrics stay neutral.
Nothing is keyed to fault kinds. Detection is untouched.

**Development (30 seen campaigns, 1,010 detected faults), round-13 system against R:**

| | Round 13 | With R |
|---|---|---|
| Root cause ranked first | 755 | 878 |
| Root cause in top 3 | 948 | 969 |
| Planner correct / unwarranted (composite) | 938 / 6 | 939 / 6 |
| Planner correct / unwarranted (strict) | 922 / 22 | 923 / 22 |

Ranked first by kind: timestamp shifts 2 → 53 (of 67), invalid values 20 → 66 (77), duplicate
events 40 → 63 (70); bad transformations unchanged at 65 of 81. No fault loses first place; one
(`heldout5-009-duplicate_events`) falls from 3rd to 4th.

**Selection rule, fixed now** (`scripts/select_trial25.py`): pooled over the 30 seen campaigns and
`tune14`, adopt R if faults ranked first rise, top-3 falls by at most one fault, detected faults are
unchanged, composite correct decisions do not fall and composite unwarranted changes do not rise.
The dry run adopts it.

### Trial 26: rule planner, three mechanisms

**Motivation.** Wrong decisions on late arrivals, volume drops and duplicate events come from (1)
delayed or re-sent records making the tasks that read them run long and finish late, alerts that
counted as changed data; (2) a source already above its usual level keeping it after a loss, read by
the trial 19 re-check as records coming back; (3) the ranker naming a task that reads a source
instead of the source, so the source checks never run.

**Changes (`recovery/planner.py`):** `TASK_TIMING` (duration, finish delay and attempts on the
source's own tasks count as timing; `failed` does not), `PRE_LEVEL` (shortfall and return measured
against the source's level over the 6 hours before the incident, floored at usual) and
`TASK_SOURCE` (a non-failed task that reads one source gets that source's checks).

**Development (30 seen campaigns, 1,038 faults), round-13 planner and ranker:**

| | Round 13 | T | L | S | All three |
|---|---|---|---|---|---|
| Correct / unwarranted (composite) | 938 / 6 | 940 / 6 | 940 / 6 | 939 / 6 | 944 / 6 |
| Correct / unwarranted (strict) | 922 / 22 | 924 / 22 | 924 / 22 | 923 / 22 | 928 / 22 |

Eight decisions become right (four volume drops, two late arrivals, two duplicate events). Two late
arrivals become wrong under `PRE_LEVEL` (`heldout7-007`, `tune4-018`): their source was above usual
before the shortfall. The window was not tuned to rescue them.

**Selection rule, fixed now** (`scripts/select_trial26.py`): each flag passes alone against the
round-13 planner if, pooled over the 30 seen campaigns and `tune14`, composite correct decisions
rise, composite unwarranted changes do not rise, strict correct decisions do not fall and strict
unwarranted changes do not rise. Passing flags are adopted together if their combination passes the
same test, otherwise the best single flag. The dry run adopts all three.

### Held-out (round 14)

The round-14 system is the round-13 system plus whatever trials 25 and 26 adopt. `heldout14a` +
`heldout14b` are scored once, pooled, against the round-13 system (main `2cf2dc3`). Targets: root
cause ranked first at least round 13's; top-3 ≥ 0.90 and at most one fault below round 13; rule
planner (composite) at least round 13's and above always-escalate; unwarranted changes not above
round 13's; strict scoring reported; detection reported against the standing targets (recall ≥ 0.90,
precision ≥ 0.85).

## Status on 2026-12-04: rounds 14 and 15 merged before scoring

Rounds 14 (trials 25, 26) and 15 (trials 27, 28) were merged to main with their flags on, as passed
on the 30 seen campaigns, so that work in progress is saved. Nothing about `tune14`, `tune15` or
the held-out campaigns has been read. Still to do, in order: score `tune14` and run
`select_trial25.py`/`select_trial26.py`; set rejected flags off and commit; score `heldout14a` +
`heldout14b` once against `2cf2dc3`. Then commit the trial 27-28 protocol before scoring `tune15`,
and score `heldout15a` + `heldout15b` once against the round-14 system.

## Trials 27 and 28: round 15 protocol

The same-hour gate suppresses recurring daily extremes. The ranker withholds the latency bonus
from tasks that only finished late, because a different task may have held up the scheduler.
The committed `select_trial27.py` and `select_trial28.py` rules judge each change independently
against the selected round-14 system on the 30 seen campaigns and `tune15` (seed 8181). If round 14
selects different flags from the development baseline, rescore the 30 seen campaigns against the
selected baseline before pooling. Report composite and strict recovery for the combined candidate.

Freeze the selected flags before scoring `heldout15a` (seed 8383) and `heldout15b` (seed 8585).
All six round-14 and round-15 campaigns were generated at `2cf2dc3` with 21 days of warm-up and a
0.35 overlap probability. Both rounds use 21 days of calibration and the existing 12-hour scoring
grace period. Compare each held-out pair against its preceding round with pooled counts. Round 15
uses the round-14 standing targets and also requires false incidents at or below the baseline and
at most one fewer detected fault. Report both recovery scores and the always-escalate baseline.
Report any failed target with the frozen settings. A new candidate needs fresh held-out campaigns.

### Round 14 tuning and freeze

Trials 25 and 26 both passed their committed rules over the 30 seen campaigns plus `tune14` (1,073
faults, 35 new). All four round-14 flags are retained. Trial 25 raised top-1 from 781 to 907 and
top-3 from 978 to 1,002, with 1,044 detections in both cases. Composite recovery rose from 966 to
967 correct decisions, with six unwarranted changes in each case. Trial 26's three planner flags
raised composite correct decisions from 966 to 971 and strict correct decisions from 950 to 955,
with unwarranted counts unchanged at six and 22 respectively. On `tune14` alone those planner flags
lost one correct decision (28 to 27), while trial 25 put three more causes in the top three (30 to
33). The pooled rule governs selection. Round 14 includes these four flags only.

### Round 15 tuning and freeze

Trials 27 and 28 both passed over the 30 seen campaigns plus `tune15` (1,073 faults, 35 new). The
same-hour gate raised pooled alert precision from 0.9020 to 0.9134 and cut false incidents from 546
to 426. Detections and top-3 hits fell by one each, meeting the trial's limits. With the gate off,
the waiting-task change raised top-1 from 906 to 915 and top-3 from 1,002 to 1,007. Planner decisions
improved from 976 to 978 composite and from 960 to 962 strict, with six and 22 unwarranted changes
respectively in both cases. On `tune15` the combined candidate cut false incidents from 14 to 9,
with the same 34 detections, 33 top-3 hits, and 32 correct decisions with zero unwarranted changes
under both scoring methods. Both round-15 flags are frozen on for the held-out comparison.

### Held-out outcomes

Both frozen configurations passed their pooled targets. Round 14 put 72 of 75 detected faults
in the top three, up from 70. Round 15 cut false incidents from 30 to 26 and tied round 14 on
recall, top-three ranking and recovery on the same faults. See the [paired results and raw
reports](../benchmarks/RESULTS.md#rounds-14-and-15).

## Trials 29 and 30: round 16, rejected on development (2026-12-04)

Both were tried on the 30 seen campaigns with the round-15 system as the baseline and rejected by
their committed rules. Their code stays on branches `improve/round16-split` (`45b1013`) and
`improve/round16-delay` (`3ef11dd`) and is not merged.

- **Trial 29, split overlapping faults where a waiting task joins two incidents
  (`SPLIT_OVERLAPS`).** Rejected: unwarranted planner changes rose from 6 to 7.
- **Trial 30, inhibit queue-wait alerts that an upstream delay explains (`INHIBIT_QUEUE_WAIT`).**
  Detection improved (alert precision 0.938, false incidents 417 → 344), but the rule planner fell
  from 947 to 943 correct and unwarranted changes rose from 6 to 9, so the rule rejects it. Most of
  the planner loss is composite credit that came from escalating false alerts, so part of the loss
  may be a scoring artefact; this was not tested further.

## Round 17 protocol

Round 15 is the baseline. Its two campaigns are now development cases, along with `tune14`,
`heldout14a`, `heldout14b`, and `tune15`. Investigate root-cause ranking, recovery scoring, and false
incidents separately. Compare runtime candidates independently and jointly against round 15 on
the same campaigns. Keep the existing recovery scores for comparisons and report any new
operation-attribution metric alongside them.

The fresh validation pair is `round17a` (seed 93917, 18 orders per hour) and `round17b` (seed 94723,
35 orders per hour), generated with the round-15 simulator at `9e8efef`. Both use seven days of
warm-up and calibration, 10 scheduled incidents, a 0.75 probability of pairing, and the
`packed_faults` scenario (8–16 hours between scheduled incidents). These are small, low-traffic
stress campaigns. They complement the earlier 21-day calibration campaigns.

Keep runtime candidates disabled until they improve their target on the pooled development
campaigns and on the pooled fresh pair. The targets are more top-three root-cause hits, fewer false
incidents, and more correctly attributed recovery decisions, respectively. Reject configurations
that lose detections, top-three hits, or correct recovery decisions, or increase false incidents,
unwarranted changes under either historical score, or unattributed mutating targets. Compare the
selected candidates jointly before changing defaults. A tie on the candidate's target on the fresh
pair leaves it experimental. A scoring-only change must preserve the historical metrics and
distinguish a repair for a simultaneous fault from an unrelated mutation.

### Round 17 outcome

The alert candidate passed independently and is enabled for primary grouping. It removed 20 false
incidents across the six development campaigns and one on the fresh pair. The fresh-pair
evidence is thin: one false incident (5 → 4) on two small, low-traffic campaigns of 30 faults, so
the adoption rests mostly on the development campaigns, which are now seen data. Both ranking and recovery
improved on development and tied on their fresh targets. Both flags remain off. The combined fresh
run matched the alert candidate alone, with 26 of 30 faults detected. The additive recovery
attribution score is available from `evaluate-recovery`. See the
[paired results](../benchmarks/RESULTS.md#round-17).

To replay the comparison against the round-15 baseline from finished campaign directories:

```bash
python scripts/compare_campaign_variants.py round17a round17b --var var --out var/round17-results \
  --calibration-days 7 --flag ranking:RESERVE_INDEPENDENT_CAUSE \
  --flag grouping:SUPPRESS_EXPLAINED_WAIT_INCIDENTS --flag recovery:RECHECK_REQUIRES_BURST
```


## Trial 31: round 18, explain away a failed task (protocol, 2026-12-05)

**Problem.** On the round-15 pair the evidence ranker puts the true cause in the top 3 for 36 of 42
overlapping faults against 35 of 35 single faults. In the three overlapping misses on `heldout15a`
the other fault is a crashed task ranked first, and places 2 and 3 go to that task's own inputs (its
ingest task and source), which explain the same alerts again; the second fault's cause, ranked 1st
or 2nd on its own alerts, falls to 4th-11th.

**Change (`EXPLAIN_AWAY_FAILED_TASK` in `rca/ranking.py`).** When the first hypothesis is a task with
its own failure or retry alerts, places 2 and 3 are re-ranked on the alerts it does not explain:
everything except its own alerts, alerts below it in the lineage, and scheduler waits
(`finish_delay_s`). This is the same explain-away step shared compute already gets
(`EXPLAIN_AWAY_INFRA`, trial 20). The first place never changes. If no alert is left, nothing
changes.

**Data.** Development: the 30 earlier seen campaigns plus `tune14`, `heldout14a/b`, `tune15`,
`heldout15a/b` (36 campaigns; `round17a/b` are no longer on disk). Tuning: `tune18`. Held-out:
`heldout18a` + `heldout18b`, generated from main `a1f7dfd` before any round-18 code existed.
Baseline: main after round 17 (`scripts/score_trial31.py`).

**Selection rule, fixed now** (`scripts/select_trial31.py`): pooled over the development campaigns
and `tune18`, adopt only if top-3 rises, top-1 does not fall, detection is unchanged, composite
correct planner decisions do not fall, and unwarranted changes do not rise under composite or strict
scoring. Otherwise the flag is off.

### Trial 31: diagnosis and selection (2026-12-05)

**Diagnosis (flag off, 36 development campaigns).** 558 overlapping faults are detected and 513 have
the true cause in the top 3; 671 single faults are detected and 669 do. Of the 45 overlapping misses:

- 34 share their incident with another fault whose cause ranks first, and their own alerts alone
  would put their cause in the top 3 (the other fault is a crashed task in 16, resource pressure in
  7, and a data fault in the rest);
- 7 miss even on their own alerts (ranking);
- 4 are ranked in the top 3 in another incident that holds some of their alerts, so grouping split
  them and the scored incident is the wrong one.

**Development (36 campaigns, `scripts/score_trial31.py`).** Top 3 1182 → 1199 of 1229 detected
(overlapping 513 → 530 of 558, single unchanged at 669 of 671); ranked first unchanged at 1071;
detection, false incidents (398) and every planner decision unchanged (composite 1141 correct, 8
unwarranted; strict 1120 correct, 29 unwarranted). 17 faults move into the top 3 (each to 2nd
place), none moves out.

**`tune18`.** No change: top 3 31 of 33 (overlapping 14 of 16), ranked first 29, planner 31 correct
and 0 unwarranted (strict 30 and 1). The change does not fire on its two overlapping misses.

**Pooled (development + `tune18`), the committed rule:** top 3 1213 → 1230, top 1 1100 → 1100,
detection unchanged, composite correct 1172 → 1172, unwarranted 8 → 8, strict unwarranted 30 → 30.
**ADOPT**: `EXPLAIN_AWAY_FAILED_TASK = True`. On `tune18` alone it ties, so the evidence for the
change is the development set, which earlier rounds were tuned on; the held-out pair decides.
Raw output: `docs/benchmarks/results/trial31/`.

Not addressed: the 7 overlapping misses beside resource pressure (shared compute is already
explained away; these stay crowded), the 7 ranking misses and the 4 split by grouping.

## Trial 32: round 18, rule planner (2026-12-05)

Baseline: main `a1f7dfd` (round 17). Development data: every seen campaign on disk, the 30 earlier
ones plus `tune14`, `heldout14a`, `heldout14b`, `tune15`, `heldout15a` and `heldout15b` (36
campaigns, 1,264 faults, 21 days of calibration). `round17a` and `round17b` are no longer on disk
and are not included. Nothing from `tune18`, `heldout18a` or `heldout18b` was read.

### Where the planner goes wrong (development, round-17 planner)

1,141 of 1,264 decisions are correct (composite), 8 are unwarranted changes, 80 are wrong and 35
faults are not detected. Strict scoring finds 29 unwarranted changes; 21 of them are repair plans
that also escalate, and the target-attributed score finds 17 of those 21 aim their repair at
another fault in the same incident. Of the 96 decisions that are wrong under composite or
attributed scoring:

| Group | Decisions | Why |
|---|---:|---|
| Late arrival escalated | 23 | 14 show no burst and under half the shortfall back after 18 h; 6 share the source's lineage with alerts that changed values (4 of them a gold ratio such as `captured_per_order`); 3 are ranked on shared compute |
| Bad transformation blamed on a source or shared compute | 17 | The ranker puts a source or `infra:compute` first. In 11 of 15 source cases the source's bronze values also moved or the fault shows only on a gold measure |
| Repeated records escalated | 12 | Mostly overlapping a bad transformation on the same source, or ranked on shared compute |
| Volume drop monitored as delayed | 11 | The counts after the incident exceed the deficit without a catch-up burst |
| Composite unwarranted change | 8 | Rebuilds or reruns for another task's fault |
| Composite correct, attributed wrong | 8 | The repair is right for a paired fault, but the fault's own alerts sit inside the repaired task's lineage, so they are not escalated |
| Other | 17 | Crashes, value drift, timestamp shifts and null injections ranked on the wrong task |

### Candidates

- **`UPSTREAM_UNEXPLAINED` (new).** A repair plan for a task escalates the incident's alerts
  outside that task's lineage (trial 21). The lineage included the task's inputs, but a failed or
  misbehaving run cannot change what was written before it ran. With the flag, alerts on the
  task's inputs are escalated with the rest.
- **`RECHECK_REQUIRES_BURST` (round 17's recovery candidate, re-tested).** A source shortfall is
  monitored as delayed only if a catch-up burst follows it. Round 17 left it off after it tied on
  its 30-fault fresh pair. Its development gains below include campaigns round 17 developed it on.

Rejected on development and removed from the code (negative results):

- **Cap on the returned fraction** (monitor only if at most twice the shortfall came back). It
  assumed delayed records return once, so a much larger "return" is the source running high. False:
  8 true late arrivals return 2.2 to 6 times the measured shortfall, because the deficit is
  measured against a usual level that the catch-up overshoots. Composite 1,141 → 1,136.
- **Rebuild the silver task when the top hypothesis is a source** whose bronze values did not move
  but its silver values did. It catches 4 bad transformations, but each incident also holds another
  fault on the same source (repeated records three times, a schema change once), and the rebuild is
  an unwarranted change for that fault: composite correct 1,141 → 1,144 but composite unwarranted
  8 → 12, strict unwarranted 29 → 33.

### Development result (36 campaigns, 1,264 faults)

| Variant | Correct | Unwarranted | Strict correct | Strict unwarranted | Attributed correct | Unwarranted targets |
|---|---:|---:|---:|---:|---:|---:|
| Round-17 planner | 1,141 | 8 | 1,120 | 29 | 1,134 | 0 |
| `RECHECK_REQUIRES_BURST` | 1,146 | 8 | 1,125 | 29 | 1,139 | 0 |
| `UPSTREAM_UNEXPLAINED` | 1,142 | 7 | 1,120 | 29 | 1,134 | 0 |
| Both | 1,147 | 7 | 1,125 | 29 | 1,139 | 0 |

The burst requirement turns 8 monitored volume drops into escalations (right) and 3 late arrivals
into escalations (wrong). The upstream rule turns one unwarranted gold rerun (`heldout3-005b`) into
a rerun plus an escalation. Both flags are set on, as the rule below adopts both on these
campaigns. The gain is small, and most of it is a flag that already tied once on fresh data.

**Selection rule, fixed now** (`scripts/select_trial32.py`): each flag passes alone against the
round-17 planner if, pooled over the 36 development campaigns and `tune18`, composite correct
decisions rise, composite and strict unwarranted changes do not rise, strict and target-attributed
correct decisions do not fall, and distinct unwarranted plan targets do not rise. Passing flags are
adopted together if their combination passes too, otherwise the single passing flag with the most
composite correct decisions. Flags that do not pass are set off before held-out scoring.

Replay: `python scripts/replay_planner_variants.py cache <camps> --var var --cache <dir>`, then
`... run <camps> --var var --cache <dir> --variants scripts/trial32_variants.json --out <dir>
--trial 32`, then `python scripts/select_trial32.py <dir> <camps>`. Development rows:
`docs/benchmarks/results/recovery32/`.

### Trial 32: tune18 and the decision (2026-12-05)

`tune18` (34 faults, generated from `a1f7dfd` before any round-18 code) was scored once with all four
variants (`docs/benchmarks/results/recovery32/recovery-tune18-trial32.json`).

| Variant | `tune18` correct / unwarranted | Strict correct / unwarranted | Attributed correct | Pooled with development: correct / unwarranted / strict / attributed |
|---|---|---|---:|---|
| Round-17 planner | 31 / 0 | 30 / 1 | 31 | 1,172 / 8 / 1,150 (30) / 1,165 |
| `RECHECK_REQUIRES_BURST` | 31 / 0 | 30 / 1 | 31 | 1,177 / 8 / 1,155 (30) / 1,170 |
| `UPSTREAM_UNEXPLAINED` | 31 / 0 | 30 / 1 | 31 | 1,173 / 7 / 1,150 (30) / 1,165 |
| Both | 31 / 0 | 30 / 1 | 31 | 1,178 / 7 / 1,155 (30) / 1,170 |

**Neither flag changed any `tune18` decision.** The committed rule pools development and `tune18`,
so it adopts both flags on their development gain; both stay on for the held-out pair. On `tune18`
alone the rule would reject both (no gain). The evidence for the two flags is therefore entirely
the development campaigns, which earlier rounds were also tuned on, and for
`RECHECK_REQUIRES_BURST` it is the second fresh set in a row where it changed nothing.

The `tune18` misses are the patterns listed above: a late arrival escalated as a source problem
(`tune18-000`), a bad transformation blamed on its source (`tune18-008b`), a schema drift whose
rerun-and-escalate plan is correct except under strict scoring (`tune18-001`), and one late arrival
not detected (`tune18-021`).

## Trial 33: round 18, freshness floor (protocol, 2026-12-05)

**Diagnosis on development campaigns** (current primary at `a1f7dfd`; alert dumps of the 36 seen
campaigns with finished directories; `round17a`/`round17b` are no longer on disk). Freshness rules
measure minutes since a silver table's newest event. Their false alerts are small lags: on the
first 12 campaigns dumped (all 36: see the result below), all 54 false freshness alerts had a lag under 23 minutes, against service
levels of 120 to 240 minutes, none above the service level, and 44 of them fell at 18:00 to 21:00.
36 of the 54 were alone in an incident, so each was a false incident: 36 of the 87 false incidents
in those campaigns were freshness-only. True freshness alerts are mostly whole missed hourly runs
(lags of 60, 120, 180 minutes and more) or negative lags (events stamped days ahead).

**Change (`engine.FRESHNESS_FLOOR`, `FRESHNESS_FLOOR_MINUTES = 30`).** Pipelines run hourly. A
freshness lag of at least 0 and under half a run interval means the latest run delivered data and
only its last minutes were quiet, so that hour is not alerted on a freshness rule. Negative lags and
lags of 30 minutes or more alert as before; other metrics are untouched. The 30 minutes come from the
run interval, not from the false alerts: any floor between 23 and 59 minutes removes the same false
alerts on the dumped campaigns. Known cost: true freshness alerts with short lags are lost (several
sit inside larger true incidents; three were alone), so a fault may lose its first alert or its
detection; the rule below checks this. Unit test:
`test_freshness_floor_drops_short_lags_but_keeps_missed_runs_and_future_events`.

**Selection rule, fixed before `tune18` is scored** (`scripts/select_trial33.py`, scored by
`scripts/score_trial33.py` against the current primary). Pooled over the seen development campaigns
and `tune18`, the floor is adopted only if false incidents fall, detected faults do not fall, faults
with the cause in the top 3 do not fall, composite correct recovery decisions do not fall, and
composite and strict unwarranted changes do not rise. Otherwise it stays off. It is set on in the
branch only if the same rule passes on the development campaigns alone.

### Trial 33: development result (2026-12-05), rejected

Full diagnosis over the 36 dumped seen campaigns (1,264 faults; current primary): 398 false
incidents, 120 of them freshness-only. All 178 false freshness alerts had a lag under the service
level (none above), mostly at 18:00-21:00; 429 freshness alerts were true, 96 of them above the
service level.

`scripts/score_trial33.py` on the same 36 campaigns, current primary without and with the floor:

| Pooled | Floor off | Floor on |
|---|---|---|
| False incidents | 398 | 277 |
| Faults detected | 1,229 | 1,223 |
| Cause in the top 3 | 1,182 | 1,177 |
| Correct decisions / unwarranted (composite) | 1,141 / 8 | 1,131 / 10 |
| Correct / unwarranted (strict) | 1,120 / 29 | 1,113 / 28 |

The committed rule rejects it: false incidents fall by 30%, but six faults are no longer detected (3
timestamp shifts, 3 volume drops) and ten recovery decisions go wrong. Those faults' only early sign
is a short freshness lag: a timestamp shift of an hour or less, or a volume drop that leaves longer
gaps between events (`tune9-018` inventory, 21.6 minutes; `heldout9b-000`, `heldout10a-013b`).
`FRESHNESS_FLOOR` stays off; `tune18` is not needed to decide.

Also checked, and not pursued: measuring the lag in events' worth at the hour's usual traffic
(usual rows per minute × lag, a Poisson quiet-stretch test). True and false short-lag alerts overlap
on that scale too (true alerts from 2.7 events' worth, false up to 13), so any cut-off that removes
most false alerts also removes true ones. Short freshness lags carry real evidence for volume drops
and timestamp shifts; the false ones need context other than the lag itself (for example whether
anything else on the table or its source looks wrong), which belongs in grouping, not detection.

## Round 18 held-out protocol (2026-12-05)

The round-18 system is main `8f7614d` (round 17) plus the flags adopted on development and `tune18`:
`EXPLAIN_AWAY_FAILED_TASK` (trial 31), `RECHECK_REQUIRES_BURST` and `UPSTREAM_UNEXPLAINED`
(trial 32). `FRESHNESS_FLOOR` (trial 33) stays off. This commit freezes it. `heldout18a` (seed 9393)
and `heldout18b` (seed 9595), generated from `a1f7dfd` before any round-18 code existed, have not
been read. They are scored once, pooled, with `datasentinel evaluate` and `evaluate-recovery
--planner rule` (21 calibration days), the round-18 system against the round-17 system on the same
faults.

Targets: top-3 root cause at least round 17's and at least 0.90; top-3 on overlapping faults at
least round 17's; top-1 not below round 17's; rule planner correct (composite) at least round 17's
and above always-escalate; unwarranted changes (composite) not above round 17's. Strict scoring is
reported. No round-18 flag changes detection, so recall, alert precision and false incidents must
equal round 17's (any difference is a bug) and are reported against the standing targets (recall
≥ 0.90, precision ≥ 0.85).

Known weakness, stated before scoring: none of the three adopted flags changed a `tune18` result.
Their support is the development campaigns, which earlier rounds were also tuned on.

### Round 18 held-out result (2026-12-05)

`heldout18a` + `heldout18b` (79 faults, 44 detected faults in overlapping groups) scored once,
round 18 (`8075fa2`) against round 17 (`8f7614d`).

| | Round 17 | Round 18 |
|---|---:|---:|
| Detection recall | 75/79 (0.949) | same |
| Alert precision / false incidents per day | 0.905 / 0.22 | same |
| Top-1 root cause | 65/75 (0.867) | 65/75 |
| Top-3 root cause | 70/75 (0.933) | **73/75 (0.973)** |
| Top-3, single / overlapping faults | 31/31 / 39/44 | 31/31 / **42/44** |
| Rule planner correct / unwarranted (composite) | 72/79 / 0 | 72/79 / 0 |
| Strict correct / unwarranted | 69/79 / 3 | 69/79 / 3 |
| Target-attributed correct / unwarranted targets | 71/79 / 0 | 71/79 / 0 |
| Always escalate | 58/79 (0.734) | 58/79 |

Every target is met. Detection is identical, as it must be (same alerts and incidents per
campaign). Trial 31 moved 3 overlapping faults into the top three and none out. **The two planner
flags of trial 32 changed no held-out decision**: no plan differs from round 17's. For
`RECHECK_REQUIRES_BURST` this is the third fresh set in a row (round-17 pair, `tune18`, this pair)
with no effect; it stays on because the committed rule adopted it, but there is no fresh evidence
that it helps. Late arrivals remain the weakest kind: 3 of 7 right (1 not detected, 3 escalated).

