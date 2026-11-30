"""Run the frozen system across the stress scenarios (datasentinel.simulation.stress).

    python scripts/run_scenarios.py all --tag s1 --seed 7001 [--workers 3] [--scenarios a,b] [--incidents 14]
    python scripts/run_scenarios.py one <scenario> --tag s1 --seed 7001 [--incidents 14]
    python scripts/run_scenarios.py summary --tag s1

Each scenario gets its own campaign (``var/stress/<tag>/<scenario>``, truth in ``var/truth``), with
all 14 fault kinds and a third of faults overlapping, scored with the frozen primary detector
configuration and the rule planner. ``summary`` writes
``docs/benchmarks/results/stress-<tag>.json`` and prints one row per scenario. Scenario seeds are
``seed + index``, so every scenario gets different faults. Run from the repository root (paths in
the results stay relative).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from datasentinel.simulation.scenarios import FACTORIES
from datasentinel.simulation.stress import SCENARIOS

RESULTS = Path("docs/benchmarks/results")
WARMUP_DAYS = 21
COMBINED_RATE = 0.35


def _paths(tag: str, scenario: str) -> tuple[Path, Path, Path]:
    return (
        Path("var/stress") / tag / scenario,
        Path("var/truth") / f"stress-{tag}-{scenario}.db",
        Path("var/stress") / tag / f"{scenario}.json",
    )


def _primary_config():  # type: ignore[no-untyped-def]
    from datasentinel.evaluation.run import DEFAULT_CONFIGS  # noqa: PLC0415
    from datasentinel.incidents import PRIMARY_GROUPING  # noqa: PLC0415

    matches = [
        c
        for c in DEFAULT_CONFIGS
        if c.name.startswith("rolling_z_bwi_x1.5_vsrw_dg") and c.grouping == PRIMARY_GROUPING
    ]
    if len(matches) != 1:
        raise SystemExit(f"expected one configuration with the primary grouping, found {len(matches)}")
    return matches[0]


def one(scenario: str, tag: str, seed: int, incidents: int) -> None:
    from datasentinel.cli.main import main as cli  # noqa: PLC0415
    from datasentinel.evaluation import recovery_eval  # noqa: PLC0415
    from datasentinel.evaluation.run import evaluate_campaign  # noqa: PLC0415

    spec = SCENARIOS[scenario]
    data, truth, out = _paths(tag, scenario)
    calibration = spec.calibration_days or WARMUP_DAYS
    started = time.perf_counter()
    if not truth.exists():
        data.parent.mkdir(parents=True, exist_ok=True)
        truth.parent.mkdir(parents=True, exist_ok=True)
        code = cli(
            [
                "campaign", "--name", f"stress-{tag}-{scenario}", "--seed", str(seed),
                "--data-dir", str(data), "--truth", str(truth), "--incidents", str(incidents),
                "--combined-rate", str(COMBINED_RATE), "--warmup-days", str(WARMUP_DAYS),
                "--kinds", ",".join(FACTORIES), "--scenario", scenario,
            ]
        )  # fmt: skip
        if code:
            raise SystemExit(code)
    config = _primary_config()
    detection = evaluate_campaign(data, truth, calibration_days=calibration, configs=[config])
    recovery = recovery_eval.evaluate_recovery_decisions(data, truth, calibration_days=calibration)
    record = {
        "scenario": scenario,
        "description": spec.description,
        "seed": seed,
        "calibration_days": calibration,
        "config": config.name,
        "detection": detection["results"][0],
        "recovery": {k: v for k, v in recovery.items() if k != "rows"},
        "recovery_rows": recovery["rows"],
        "wall_s": round(time.perf_counter() - started, 1),
    }
    out.write_text(json.dumps(record, indent=2, default=str), encoding="utf-8")
    print(f"done {scenario} in {record['wall_s']} s", flush=True)


def run_all(tag: str, seed: int, workers: int, names: list[str], incidents: int) -> None:
    pending = [(name, seed + list(SCENARIOS).index(name)) for name in names]
    running: list[tuple[str, subprocess.Popen[bytes]]] = []
    failed = []
    log_dir = Path("var/logs")
    log_dir.mkdir(parents=True, exist_ok=True)
    while pending or running:
        while pending and len(running) < workers:
            name, s = pending.pop(0)
            log = (log_dir / f"stress-{tag}-{name}.log").open("wb")
            cmd = [sys.executable, __file__, "one", name, "--tag", tag, "--seed", str(s),
                   "--incidents", str(incidents)]  # fmt: skip
            running.append((name, subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT)))  # noqa: S603
            print(f"started {name} (seed {s})", flush=True)
        time.sleep(10)
        for name, proc in list(running):
            if proc.poll() is not None:
                running.remove((name, proc))
                print(f"finished {name}: exit {proc.returncode}", flush=True)
                if proc.returncode:
                    failed.append(name)
    summary(tag)
    if failed:
        raise SystemExit(f"failed: {', '.join(failed)}")


def summary(tag: str) -> None:
    rows = []
    for name in SCENARIOS:
        out = _paths(tag, name)[2]
        if not out.exists():
            continue
        r = json.loads(out.read_text(encoding="utf-8"))
        d, rec = r["detection"], r["recovery"]
        overlap = d["rca_by_overlap"]["overlapping"]
        rows.append(
            {
                "scenario": name,
                "description": r["description"],
                "seed": r["seed"],
                "faults": d["faults"],
                "recall": d["recall"],
                "alert_precision": d["alert_precision"],
                "false_incidents_per_day": d["false_incidents_per_day"],
                "median_latency_hours": d["median_latency_hours"],
                "top1": d["rca"]["evidence"]["top1"],
                "top3": d["rca"]["evidence"]["top3"],
                "top3_overlapping": overlap.get("evidence_top3") if overlap["detected"] else None,
                "planner_valid": rec["correct_rate_all_faults"],
                "always_escalate": rec["baselines"]["always_escalate"],
                "unwarranted_changes": rec["unwarranted_changes"],
                "per_kind_detected": {k: f"{v['detected']}/{v['faults']}" for k, v in d["per_kind"].items()},
                "planner_per_kind": rec["per_kind"],
            }
        )
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / f"stress-{tag}.json"
    path.write_text(json.dumps({"tag": tag, "scenarios": rows}, indent=2, default=str), encoding="utf-8")
    head = (
        "scenario",
        "faults",
        "recall",
        "prec",
        "false/d",
        "top-1",
        "top-3",
        "ov top-3",
        "plan",
        "esc",
        "unw",
    )
    print(f"{head[0]:18}" + "".join(f"{h:>9}" for h in head[1:]))
    for r in rows:
        cells = (r["faults"], r["recall"], r["alert_precision"], r["false_incidents_per_day"], r["top1"],
                 r["top3"], r["top3_overlapping"], r["planner_valid"], r["always_escalate"],
                 r["unwarranted_changes"])  # fmt: skip
        print(f"{r['scenario']:18}" + "".join(
            f"{c:>9}" if isinstance(c, int) else f"{'-':>9}" if c is None else f"{c:>9.2f}" for c in cells
        ))  # fmt: skip
    print(f"wrote {path}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_all = sub.add_parser("all")
    p_one = sub.add_parser("one")
    p_one.add_argument("scenario", choices=list(SCENARIOS))
    for p in (p_all, p_one):
        p.add_argument("--tag", required=True)
        p.add_argument("--seed", type=int, required=True)
        p.add_argument("--incidents", type=int, default=14)
    p_all.add_argument("--workers", type=int, default=3)
    p_all.add_argument("--scenarios", help="comma-separated (default: all)")
    p_sum = sub.add_parser("summary")
    p_sum.add_argument("--tag", required=True)
    args = parser.parse_args()
    if args.cmd == "one":
        one(args.scenario, args.tag, args.seed, args.incidents)
    elif args.cmd == "all":
        names = args.scenarios.split(",") if args.scenarios else list(SCENARIOS)
        unknown = set(names) - set(SCENARIOS)
        if unknown:
            raise SystemExit(f"unknown scenarios: {sorted(unknown)}")
        run_all(args.tag, args.seed, args.workers, names, args.incidents)
    else:
        summary(args.tag)


if __name__ == "__main__":
    main()
