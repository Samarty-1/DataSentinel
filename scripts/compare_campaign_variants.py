"""Compare candidate boolean flags against round 15 on completed campaigns."""

from __future__ import annotations

import argparse
import json
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from score_rounds_14_15 import Configuration, evaluate

from datasentinel.detection import engine, inhibition
from datasentinel.incidents import grouping
from datasentinel.rca import ranking
from datasentinel.recovery import planner

MODULES = {
    "detection": engine,
    "grouping": grouping,
    "inhibition": inhibition,
    "ranking": ranking,
    "recovery": planner,
}
ROUND_15 = Configuration(relocate=True, planner_flags="TLS", same_hour=True, waiting=True)


def variant_flag(value: str) -> tuple[str, str]:
    module, separator, flag = value.partition(":")
    if not separator or module not in MODULES or getattr(MODULES[module], flag, None) is not False:
        raise argparse.ArgumentTypeError(
            f"expected module:flag for a candidate defaulting off, got {value!r}"
        )
    return module, flag


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("campaign", nargs="+")
    parser.add_argument("--var", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--calibration-days", type=int, default=21)
    parser.add_argument("--flag", type=variant_flag, action="append", default=[])
    parser.add_argument(
        "--combined-only", action="store_true", help="compare only the joint candidate with baseline"
    )
    args = parser.parse_args()
    flags = list(dict.fromkeys(args.flag))
    if args.calibration_days <= 0:
        parser.error("--calibration-days must be positive")
    if args.combined_only and len(flags) < 2:
        parser.error("--combined-only requires at least two flags")

    variants = {"base": []}
    if not args.combined_only:
        variants.update({f"{module}:{flag}": [(module, flag)] for module, flag in flags})
    if len(flags) > 1:
        variants["combined"] = flags
    args.out.mkdir(parents=True, exist_ok=True)
    for campaign in args.campaign:
        results = {}
        for name, enabled in variants.items():
            with ExitStack() as stack:
                for module, flag in enabled:
                    stack.enter_context(patch.object(MODULES[module], flag, True))
                (result,) = evaluate(
                    args.var,
                    campaign,
                    [ROUND_15],
                    calibration_days=args.calibration_days,
                    include_attribution=True,
                )
            results[name] = result | {"candidate_flags": [f"{module}:{flag}" for module, flag in enabled]}
        payload = {"campaign": campaign, "calibration_days": args.calibration_days, "variants": results}
        (args.out / f"{campaign}.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        print(f"Scored {campaign}", flush=True)


if __name__ == "__main__":
    main()
