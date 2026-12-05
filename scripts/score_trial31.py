"""Score trial 31 (``EXPLAIN_AWAY_FAILED_TASK``) against the current main system on finished campaigns.

Usage: python scripts/score_trial31.py <out dir> <campaign> [<campaign> ...] [--var var]

The baseline is main after round 17: the round-15 ranker and planner flags, the same-hour gate and
explained-wait suppression, with ``RESERVE_INDEPENDENT_CAUSE`` and ``RECHECK_REQUIRES_BURST`` off.
Writes, per campaign, ``rca-<camp>-trial31.json`` and ``recovery-<camp>-trial31.json`` in the
format ``scripts/select_trial31.py`` reads, plus ``detect-<camp>-trial31.json`` with both runs'
detection counts.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from unittest.mock import patch

from score_rounds_14_15 import Configuration, evaluate

from datasentinel.rca import ranking
from datasentinel.recovery import planner

MAIN = Configuration(relocate=True, planner_flags="TLS", same_hour=True, waiting=True)
DETECTION_KEYS = ("faults", "detected", "alerts", "tp", "incidents", "false_incidents")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("campaign", nargs="+")
    parser.add_argument("--var", type=Path, default=Path("var"))
    args = parser.parse_args()
    if {"heldout18a", "heldout18b"} & set(args.campaign):
        parser.error("held-out campaigns are scored once, by the held-out script")
    args.out.mkdir(parents=True, exist_ok=True)
    for campaign in args.campaign:
        runs = {}
        for name, on in (("base", False), ("new", True)):
            with (
                patch.object(ranking, "EXPLAIN_AWAY_FAILED_TASK", on),
                patch.object(ranking, "RESERVE_INDEPENDENT_CAUSE", False),
                patch.object(planner, "RECHECK_REQUIRES_BURST", False),
            ):
                (runs[name],) = evaluate(args.var, campaign, [MAIN], suppress_explained_wait_incidents=True)
        base, new = runs["base"], runs["new"]
        rca = [
            {
                "fault": a["fault"],
                "kind": a["kind"],
                "detected": a["detected"],
                "overlapping": a["overlapping"],
                "base": a["rank"],
                "new": b["rank"],
            }
            for a, b in zip(base["rows"], new["rows"], strict=True)
        ]
        recovery = [
            {
                "fault": a["fault"],
                "kind": a["kind"],
                "base": a["composite"],
                "new": b["composite"],
                "base_strict": a["strict"],
                "new_strict": b["strict"],
            }
            for a, b in zip(base["rows"], new["rows"], strict=True)
        ]
        detect = {name: {k: run[k] for k in DETECTION_KEYS} for name, run in runs.items()}
        for kind, payload in (("rca", rca), ("recovery", recovery), ("detect", detect)):
            (args.out / f"{kind}-{campaign}-trial31.json").write_text(
                json.dumps(payload, indent=1) + "\n", encoding="utf-8"
            )
        print(f"Scored {campaign}", flush=True)


if __name__ == "__main__":
    main()
