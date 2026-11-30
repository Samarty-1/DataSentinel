"""Trial 17 selection rule, fixed before ``tune6`` is scored (docs/research/TRIALS.md, trial 17).

Usage: python scripts/select_trial17.py <evaluation.json> [<evaluation.json> ...]

Candidates are the round-5 primary (``rolling_z_bwi_x1.5_vsrw_dg``) and the same with bridge
splitting and weak-fragment folding (``_br_fw``), with corroboration of lone weak alerts at 1.25 or
1.5 (``_br_fw_c1.25``, ``_br_fw_c1.5``). Means are over the given campaigns.

1. Grouping: ``_br_fw`` is used if its mean top-3 root-cause accuracy is no more than 0.005 below the
   round-5 primary's and its mean false incidents per day is no higher. Otherwise the round-5
   grouping is kept and corroboration is not considered.
2. Corroboration: the largest threshold (0, 1.25, 1.5) whose recall is at least 0.90 on every
   campaign and whose mean recall is at most 0.01 below that of no corroboration.

The ranker change (shared compute needs four independent stressed tasks) and the planner rule
(re-sent records are monitored) are not selected here: they are part of the round-6 code and are
judged on ``heldout6`` against the round-5 system.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

BASE = "rolling_z_bwi_x1.5_vsrw_dg"
REFINED = BASE + "_br_fw"
THRESHOLDS = (0.0, 1.25, 1.5)
MAX_TOP3_LOSS = 0.005
MIN_RECALL = 0.90
MAX_RECALL_LOSS = 0.01


def name(k: float) -> str:
    return REFINED + (f"_c{k:g}" if k else "")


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
            "top3": sum(e["rca"]["evidence"]["top3"] for e in entries) / n,
        }

    table = {c: stats(c) for c in (BASE, *(name(k) for k in THRESHOLDS))}
    header = ("candidate", "min recall", "recall", "precision", "false inc/d", "top-3")
    print(f"{header[0]:36} " + " ".join(f"{h:>11}" for h in header[1:]))
    for config, s in table.items():
        row = (s["min_recall"], s["recall"], s["precision"], s["false_incidents"], s["top3"])
        print(f"{config:36} " + " ".join(f"{x:11.3f}" for x in row))
    base, refined = table[BASE], table[REFINED]
    use_refined = (
        refined["top3"] >= base["top3"] - MAX_TOP3_LOSS
        and refined["false_incidents"] <= base["false_incidents"]
    )
    k = 0.0
    if use_refined:
        for t in THRESHOLDS:
            s = table[name(t)]
            if s["min_recall"] >= MIN_RECALL and s["recall"] >= refined["recall"] - MAX_RECALL_LOSS:
                k = t
    selected = name(k) if use_refined else BASE
    print(f"selected: {selected} (bridge splitting and folding {use_refined}, corroborate {k:g})")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    main(sys.argv[1:])
