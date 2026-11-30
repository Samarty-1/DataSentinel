"""Trial 18 selection rule, fixed before ``tune7`` is scored (docs/research/TRIALS.md, trial 18).

Usage: python scripts/select_trial18.py <evaluation.json> [<evaluation.json> ...]

Candidates: the round-6 primary (``_br_fw_c1.25``) and the trial 18 groupings, which fold a weak part
only into a part at least three times heavier, without (``_fw3_c1.25``) and with (``_br_fw3_c1.25``)
bridge splitting. Means are over the given campaigns.

1. Eligible: recall at least 0.90 on every campaign, and mean false incidents per day at most 0.02
   above the round-6 primary's.
2. The eligible candidate with the highest mean top-3 root-cause accuracy. Candidates within 0.002
   of the best are tied; the tie goes to the lowest mean false incidents per day.

The ranker change (tasks that only finished late do not count towards shared compute) and the
planner rules (delayed records monitored; a failed ingest or silver task rerun) are part of the
round-7 code and are judged on ``heldout7`` against the round-6 system.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

PREFIX = "rolling_z_bwi_x1.5_vsrw_dg"
ROUND6 = PREFIX + "_br_fw_c1.25"
CANDIDATES = (ROUND6, PREFIX + "_fw3_c1.25", PREFIX + "_br_fw3_c1.25")
MIN_RECALL = 0.90
MAX_FALSE_INCIDENT_RISE = 0.02
TOP3_TIE = 0.002


def main(paths: list[str]) -> None:
    runs = []
    for path in paths:
        results = json.loads(Path(path).read_text(encoding="utf-8"))["results"]
        runs.append({e["config"]: e for e in results})

    def stats(config: str) -> dict[str, float]:
        entries = [r[config] for r in runs]
        n = len(entries)
        return {
            "min_recall": min(e["recall"] for e in entries),
            "recall": sum(e["recall"] for e in entries) / n,
            "precision": sum(e["alert_precision"] for e in entries) / n,
            "false_incidents": sum(e["false_incidents_per_day"] for e in entries) / n,
            "top1": sum(e["rca"]["evidence"]["top1"] for e in entries) / n,
            "top3": sum(e["rca"]["evidence"]["top3"] for e in entries) / n,
        }

    table = {c: stats(c) for c in CANDIDATES}
    header = ("candidate", "min recall", "recall", "precision", "false inc/d", "top-1", "top-3")
    print(f"{header[0]:40} " + " ".join(f"{h:>11}" for h in header[1:]))
    for config, s in table.items():
        row = (s["min_recall"], s["recall"], s["precision"], s["false_incidents"], s["top1"], s["top3"])
        print(f"{config:40} " + " ".join(f"{x:11.3f}" for x in row))
    limit = table[ROUND6]["false_incidents"] + MAX_FALSE_INCIDENT_RISE
    eligible = [
        c for c in CANDIDATES if table[c]["min_recall"] >= MIN_RECALL and table[c]["false_incidents"] <= limit
    ]
    if not eligible:
        print(f"selected: {ROUND6} (no candidate eligible; the round-6 primary is kept)")
        return
    best = max(table[c]["top3"] for c in eligible)
    tied = [c for c in eligible if table[c]["top3"] >= best - TOP3_TIE]
    selected = min(tied, key=lambda c: (table[c]["false_incidents"], CANDIDATES.index(c)))
    print(f"selected: {selected}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    main(sys.argv[1:])
