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
