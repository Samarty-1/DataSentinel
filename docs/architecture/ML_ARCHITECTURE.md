# ML Architecture

## Inputs

All models read from the metrics store, never from the ground-truth store. Metric series are keyed by
`(entity, metric)`, for example `(silver.orders, row_count)`, `(silver.orders, null_rate.customer_id)`,
`(task:build_silver_orders, duration_s)`, `(silver.orders, freshness_lag_s)`.

## Anomaly detection

Detectors share one interface: given a series' history up to time *t* and the value at *t*, return a
score and a decision. They only see the past, so evaluation is leak-free by construction.

| Tier | Detectors |
|---|---|
| Statistical | Z-score, modified Z-score (MAD), IQR, EWMA, CUSUM, seasonal residual (same hour, last N weeks) |
| Classical ML | Isolation Forest, Local Outlier Factor on multivariate feature windows |
| Deep (later) | Autoencoder or LSTM, only if it beats the statistical tier on held-out scenarios |

The ensemble combines per-detector scores after calibrating each to a false-alarm rate measured on
fault-free runs, so a threshold means "expected false alerts per series per day".

## Failure prediction

Target: does task *X* fail within horizon *h* (15, 30, 60 simulated minutes)? Features: recent
durations, retry counts, upstream anomaly scores, volume deltas, resource pressure from the
simulation's capacity model. Models in order: logistic regression → LightGBM. Calibration via
reliability curves and Brier score; lead time measured from first positive prediction to failure.

## Root cause ranking

Candidates are the nodes of the lineage graph with alerts in the incident window. Baselines:

1. **Earliest alert**: the node whose first alert came first.
2. **Most upstream alerted node**: alerted node with no alerted ancestors.
3. **Graph propagation**: personalised PageRank on the reversed lineage graph, seeded with alert
   scores, so a node scores high when alerts below it are explained by it.

The output is a ranked list with evidence (alerts, timing, graph paths) and a confidence. Ranking is
scored as top-1 and top-3 accuracy against the hidden fault location.

## Evaluation protocol

- Scenarios come from the chaos engine: fault type, location, start, duration, severity, seed.
- **Known vs held-out.** Detectors and thresholds are tuned on a set of scenario seeds and fault types;
  results are reported separately on unseen seeds and on fault *combinations* never seen in tuning.
- **Chronological splits only.** Training windows precede test windows; no random shuffling of time
  series.
- **Incident-level scoring.** An injected fault counts as detected if any alert on an affected entity
  lands inside its window plus a grace period. Alerts outside every fault window are false positives,
  reported as false alerts per series per day.
- **Metrics.** Precision, recall, F1, detection latency, false alerts per series per day, top-k RCA
  accuracy, Brier score, inference time.
- **Uncertainty.** Bootstrap confidence intervals over scenarios.
- **Trial count.** Every configuration evaluated is logged, so selection effects are visible.

## MLOps (phase 9)

Package `datasentinel.mlops`, one SQLite file per data directory (`<data-dir>/mlops/mlops.db`).
The detection models are small, so a dedicated tracking server (MLflow and the like) would add a
service without adding capability in the development profile. The tables are plain and could be
exported to one.

- **Model = fitted alert-engine state.** `AlertEngine.state()` holds the detectors, calibration
  window, per-series scale floors, every threshold and the platform multiplier.
  `AlertEngine.from_state()` restores it exactly (a test checks that the alerts are identical).
- **Registry.** Each version has a stage: `candidate`, `champion` (at most one) or `archived`.
  Promotion needs an actor, a reason and evidence, and it archives the previous champion.
  Promoting an archived version is the rollback. Transitions are append-only, enforced by SQLite
  triggers. When there is a champion, the API serves incidents from it. Otherwise the frozen primary
  configuration is fitted on request, and every incident says which of the two produced it.
- **Experiment tracking.** Every configuration `evaluate` scores, every `model fit` and every
  comparison is a run with its parameters, data window, metrics and code version (package, git
  commit, dirty flag). `docs/research/TRIALS.md` stays the narrative; this is the complete count.
- **Drift monitoring** (`model drift`, `GET /api/models/drift`), advisory only:
  - input drift is the PSI per series between the calibration window and the last *n* days, on the
    detector's own scale;
  - output drift is alert clusters per day against the model's incident budget.
  
  The recommendation is `none`, `investigate` or `recalibrate`. Nothing is refitted or promoted
  automatically.
- **Champion vs challenger** (`model compare`, in `evaluation` because it needs ground truth). Both
  models are scored from the later of their calibration ends, on the same faults. The recall
  difference is paired, bootstrapping over faults. The rule is fixed in code: recommend promotion
  only if recall is non-inferior (the lower end of the 95% interval is above −0.05) and false
  incidents per day go down, or stay equal with higher alert precision.
