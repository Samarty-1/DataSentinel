# Benchmark Plan

Results are only recorded from actual runs, with hardware, software versions, workload and duration.
Targets are research goals, not claims.

## Hardware of record

AMD Ryzen 5 5600 (6C/12T), 32 GB RAM, RTX 4070 12 GB, NVMe SSD, Windows 11 Pro, Python 3.13.

## Throughput and latency (development profile)

| Benchmark | Workload | Metrics |
|---|---|---|
| Event log produce | 1 KB records, batch sizes 1 / 100 / 1,000, 4 partitions | records/s, p50/p95/p99 append latency |
| Event log consume | Same, one and four consumers | records/s, commit latency |
| Ingestion to bronze | 100k / 1M / 10M records per simulated day | records/s, end-to-end latency, memory peak |
| Silver and gold builds | Same volumes | task duration, rows/s, files per partition |
| Query | Gold aggregations via DuckDB over Iceberg scans | p50/p95 latency |

100M records/day is attempted only if 10M/day runs within memory limits; otherwise the limit is
reported.

## Detection and diagnosis

| Benchmark | Metric |
|---|---|
| Detection | Precision, recall, F1, false alerts per series per day, detection latency (simulated minutes) |
| Root cause | Top-1 and top-3 accuracy |
| Prediction | PR-AUC, Brier score, lead time at a fixed precision |
| Recovery | Success rate, time to recover, rollback correctness |
| Agents | Top-k accuracy, evidence validity, hallucinated-evidence rate, tokens and seconds per incident |

Each is reported separately for known scenarios and held-out scenarios, with bootstrap 95% confidence
intervals over scenarios, and against the baselines described in `ML_ARCHITECTURE.md`.

## Initial targets (from the spec)

| Metric | Target |
|---|---|
| Known incident detection recall | ≥ 90% |
| Detection precision | ≥ 85% |
| Top-3 root cause accuracy | ≥ 90% |
| Approved recovery success rate | ≥ 90% on supported scenarios |
| Unauthorised recovery operations | 0 in the security suite |

Targets that are missed are reported with the reason and the proposed remediation.
