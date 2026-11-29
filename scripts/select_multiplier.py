"""Apply the trial 14 selection rule for the fixed threshold multiplier to two tune evaluations.

Eligible: recall >= 0.90 on every given campaign. Chosen: the highest mean alert precision across
them; ties go to the lower multiplier. None eligible: 1.0. Written before tune3 was scored
(docs/research/TRIALS.md, trial 14).

    python scripts/select_multiplier.py docs/benchmarks/results/tune2r.json docs/benchmarks/results/tune3.json
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

CANDIDATES = {"rolling_z": 1.0} | {f"rolling_z_x{m:g}": m for m in (1.25, 1.5, 1.75, 2.0, 2.5, 3.0)}
RECALL_GATE = 0.90


def main(paths: list[str]) -> int:
    loaded = [json.loads(Path(p).read_text(encoding="utf-8")) for p in paths]
    results = [{r["config"]: r for r in d["results"]} for d in loaded]
    rows = []
    for name, multiplier in CANDIDATES.items():
        recalls = [r[name]["recall"] for r in results]
        precisions = [r[name]["alert_precision"] for r in results]
        eligible = all(x >= RECALL_GATE for x in recalls)
        rows.append((multiplier, name, eligible, recalls, sum(precisions) / len(precisions)))
        print(
            f"{name:16} x{multiplier:<5g} recall {' / '.join(f'{x:.2f}' for x in recalls)}  "
            f"mean alert precision {rows[-1][4]:.3f}  {'eligible' if eligible else '-'}"
        )
    eligible = [r for r in rows if r[2]]
    chosen = max(eligible, key=lambda r: (r[4], -r[0])) if eligible else (1.0, "rolling_z", False, [], 0.0)
    print(f"selected: {chosen[1]} (multiplier {chosen[0]:g})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
