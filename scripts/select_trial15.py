"""Apply the trial 15 selection rule to evaluations of the selection campaigns.

Candidates: rolling_z with batch-size weighting (bw), referential inhibition (inh), both (bwi) or
neither, each at multipliers 1.0, 1.25, 1.5, 1.75, 2.0 and 2.5. Eligible: recall >= 0.90 on every
given campaign. Chosen: the highest mean alert precision across them (rounded to 3 decimals); ties
go to the lower multiplier, then to fewer options. None eligible: the round-3 primary is kept.
Written before tune4 was scored (docs/research/TRIALS.md, trial 15).

    python scripts/select_trial15.py tune2r.json tune3.json heldout3.json tune4.json
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

MULTIPLIERS = (1.0, 1.25, 1.5, 1.75, 2.0, 2.5)
OPTIONS = {"": (False, False), "bw": (True, False), "inh": (False, True), "bwi": (True, True)}
RECALL_GATE = 0.90
ROUND3 = ("rolling_z_x1.5", 1.5, False, False)


def name(tag: str, multiplier: float) -> str:
    if not tag:
        return "rolling_z" if multiplier == 1.0 else f"rolling_z_x{multiplier:g}"
    return f"rolling_z_{tag}_x{multiplier:g}"


def main(paths: list[str]) -> int:
    loaded = [json.loads(Path(p).read_text(encoding="utf-8")) for p in paths]
    results = [{r["config"]: r for r in d["results"]} for d in loaded]
    rows = []
    for tag, (bw, inh) in OPTIONS.items():
        for m in MULTIPLIERS:
            config = name(tag, m)
            recalls = [r[config]["recall"] for r in results]
            precision = round(sum(r[config]["alert_precision"] for r in results) / len(results), 3)
            top3 = sum(r[config]["rca"]["evidence"]["top3"] for r in results) / len(results)
            eligible = all(x >= RECALL_GATE for x in recalls)
            rows.append((config, m, bw, inh, eligible, precision))
            print(
                f"{config:20} recall {' / '.join(f'{x:.2f}' for x in recalls)}  mean alert precision "
                f"{precision:.3f}  mean top-3 {top3:.3f}  {'eligible' if eligible else '-'}"
            )
    eligible = [r for r in rows if r[4]]
    if eligible:
        chosen = max(eligible, key=lambda r: (r[5], -r[1], -(int(r[2]) + int(r[3]))))
        print(
            f"selected: {chosen[0]} (multiplier {chosen[1]:g}, "
            f"batch_weighting {chosen[2]}, inhibit {chosen[3]})"
        )
    else:
        print(f"none eligible: keep {ROUND3[0]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
