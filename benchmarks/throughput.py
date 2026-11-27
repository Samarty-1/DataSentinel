"""Wall-clock throughput and latency of the development event log and bronze ingestion.

Usage: python benchmarks/throughput.py --records 200000 --out docs/benchmarks/throughput.json
Reports records/s and p50/p95/p99 batch latency, with the hardware it ran on.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np

from datasentinel.contracts.data_contract import DataContract
from datasentinel.core.clock import SimulatedClock
from datasentinel.eventlog import OutgoingRecord, SqliteEventLog
from datasentinel.ingestion import BronzeIngestion, envelope
from datasentinel.lakehouse import Lakehouse
from datasentinel.pipelines.silver import CONTRACTS_DIR

T0 = datetime(2026, 1, 5, tzinfo=UTC)


def payload(i: int) -> dict[str, object]:
    return {
        "order_id": f"o{i:09d}",
        "customer_id": f"c{i % 5000}",
        "product_id": f"p{i % 300}",
        "quantity": 1 + i % 4,
        "unit_price": 10.0 + (i % 97),
        "currency": "SGD",
        "channel": "web",
        "status": "placed",
        "order_ts": (T0 + timedelta(seconds=i)).isoformat(),
    }


def percentiles(samples: list[float]) -> dict[str, float]:
    arr = np.asarray(samples) * 1000
    return {f"p{q}_ms": round(float(np.percentile(arr, q)), 3) for q in (50, 95, 99)}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--records", type=int, default=200_000)
    parser.add_argument("--batch", type=int, default=1_000)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    root = Path(tempfile.mkdtemp(prefix="ds-bench-"))
    log = SqliteEventLog(root / "log.db")
    log.create_topic("orders", 4)
    values = [envelope(f"ev{i}", "bench", T0, payload(i)) for i in range(args.records)]
    record_bytes = sum(len(v) for v in values) / len(values)

    produce_lat = []
    started = time.perf_counter()
    for i in range(0, args.records, args.batch):
        batch = [
            OutgoingRecord(key=f"o{j}", value=values[j], timestamp=T0)
            for j in range(i, min(i + args.batch, args.records))
        ]
        t = time.perf_counter()
        log.produce("orders", batch)
        produce_lat.append(time.perf_counter() - t)
    produce_s = time.perf_counter() - started

    consume_lat = []
    started = time.perf_counter()
    consumed = 0
    while records := log.poll("bench", "orders", args.batch):
        t = time.perf_counter()
        offsets: dict[int, int] = {}
        for r in records:
            offsets[r.partition] = max(offsets.get(r.partition, 0), r.offset + 1)
        log.commit("bench", "orders", offsets)
        consume_lat.append(time.perf_counter() - t)
        consumed += len(records)
    consume_s = time.perf_counter() - started

    lake = Lakehouse(f"sqlite:///{(root / 'catalog.db').as_posix()}", root / "warehouse")
    contract = DataContract.load(CONTRACTS_DIR / "orders.yaml")
    job = BronzeIngestion(
        log,
        lake,
        contract,
        topic="orders",
        bronze_table="bronze.orders_raw",
        clock=SimulatedClock(T0),
        group="bronze-bench",
        batch_size=10_000,
        max_batches=10_000,
    )
    started = time.perf_counter()
    stats = job.run()
    ingest_s = time.perf_counter() - started

    result = {
        "measured_at": datetime.now(UTC).isoformat(),
        "machine": {
            "cpu": platform.processor(),
            "cores": os.cpu_count(),
            "os": platform.platform(),
            "python": platform.python_version(),
        },
        "records": args.records,
        "record_bytes": round(record_bytes, 1),
        "produce": {
            "records_per_s": round(args.records / produce_s),
            "batch": args.batch,
            **percentiles(produce_lat),
        },
        "consume_commit": {"records_per_s": round(consumed / consume_s), **percentiles(consume_lat)},
        "bronze_ingestion": {
            "records_per_s": round(stats.written / ingest_s),
            "written": stats.written,
            "batches": stats.batches,
            "seconds": round(ingest_s, 2),
        },
    }
    log.close()
    lake.close()
    print(json.dumps(result, indent=2))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(result, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
