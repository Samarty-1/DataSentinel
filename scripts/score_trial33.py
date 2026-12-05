"""Score trial 33 (freshness floor) on finished campaigns: the current primary system without and with it.

Usage: python scripts/score_trial33.py <camp> [<camp> ...] --out <dir> [--var var]

Writes ``<dir>/trial33-<camp>.json`` with ``base`` (``FRESHNESS_FLOOR`` off) and ``new`` (on). Both
use the round-17 primary: the round-15 ranker and planner flags as committed, the same-hour gate and
explained-wait suppression. ``scripts/select_trial33.py`` applies the committed rule to these files.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from unittest.mock import patch

from score_rounds_14_15 import Configuration, evaluate
from select_trial26 import FLAGS

from datasentinel.detection import engine
from datasentinel.rca import ranking
from datasentinel.recovery import planner

CURRENT = Configuration(
    relocate=ranking.RELOCATE_INPUT_SYMPTOMS,
    planner_flags="".join(key for key, flag in FLAGS.items() if getattr(planner, flag)),
    same_hour=engine.SAME_HOUR_GATE,
    waiting=ranking.WAITING_IS_NOT_LATENCY,
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("campaign", nargs="+")
    parser.add_argument("--var", type=Path, default=Path("var"))
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    for campaign in args.campaign:
        results = {}
        for name, on in (("base", False), ("new", True)):
            with patch.object(engine, "FRESHNESS_FLOOR", on):
                (results[name],) = evaluate(
                    args.var, campaign, [CURRENT], suppress_explained_wait_incidents=True
                )
            results[name]["flags"]["FRESHNESS_FLOOR"] = on
        path = args.out / f"trial33-{campaign}.json"
        path.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
        b, n = results["base"], results["new"]
        print(
            f"{campaign}: false incidents {b['false_incidents']} -> {n['false_incidents']}, "
            f"detected {b['detected']} -> {n['detected']}, top-3 {b['top3']} -> {n['top3']}",
            flush=True,
        )


if __name__ == "__main__":
    main()
