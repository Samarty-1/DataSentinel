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
