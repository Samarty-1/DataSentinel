"""Column profiles of the rows a pipeline run just processed.

Profiles are emitted as metric points named ``profile.<stat>.<column>[=<value>]`` on the table's
entity, so drift and null-rate anomalies become ordinary time-series problems for the detectors.
"""

from __future__ import annotations

from datetime import datetime

import pyarrow as pa
import pyarrow.compute as pc

from datasentinel.contracts import MetricPoint
from datasentinel.contracts.data_contract import DataContract

# Columns with at most this many distinct values in the contract get per-value share metrics.
MAX_SHARE_VALUES = 12


def profile_batch(entity: str, batch: pa.Table, contract: DataContract, ts: datetime) -> list[MetricPoint]:
    points: list[MetricPoint] = []

    def emit(metric: str, value: float) -> None:
        points.append(MetricPoint(entity=entity, metric=metric, ts=ts, value=float(value)))

    rows = batch.num_rows
    emit("profile.rows", rows)
    if rows == 0:
        return points
    for name, spec in contract.fields.items():
        if name not in batch.column_names:
            continue
        column = batch.column(name)
        emit(f"profile.null_rate.{name}", column.null_count / rows)
        if spec.type in ("int", "float"):
            values = pc.drop_null(column)
            if len(values):
                emit(f"profile.mean.{name}", pc.mean(values).as_py())
                quantiles = pc.quantile(values, q=[0.5, 0.95]).to_pylist()
                emit(f"profile.p50.{name}", quantiles[0])
                emit(f"profile.p95.{name}", quantiles[1])
        elif spec.accepted_values is not None and len(spec.accepted_values) <= MAX_SHARE_VALUES:
            counts = {
                str(item["values"]): int(item["counts"]) for item in pc.value_counts(column).to_pylist()
            }
            for value in spec.accepted_values:
                emit(f"profile.share.{name}={value}", counts.get(value, 0) / rows)
        elif spec.type == "string" and name != contract.primary_key:
            emit(f"profile.distinct_ratio.{name}", pc.count_distinct(column).as_py() / rows)
    return points
