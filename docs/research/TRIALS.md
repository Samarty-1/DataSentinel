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
