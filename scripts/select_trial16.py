"""Trial 16 selection rule, fixed before ``tune5`` is scored (docs/research/TRIALS.md, trial 16).

Usage: python scripts/select_trial16.py <evaluation.json> [<evaluation.json> ...]

Candidates are the trial 15 primary (``rolling_z_bwi_x1.5``) with one of the volume options (none,
``vsr``, ``vsw``, ``vsrw``, each with pooled or ``_own`` thresholds) and with or without directed
grouping (``_dg``). Means are over the given campaigns.

A candidate is eligible if its recall is at least 0.90 on every campaign, its mean alert precision is
at least 0.85 and its mean false incidents per day is at most 0.60.

1. Volume option: among eligible candidates without directed grouping, the one that detects the most
   volume drops over all campaigns. Ties go to the higher mean alert precision (3 decimals), then to
   fewer detectors, then to pooled thresholds. If none is eligible, no volume option.
2. Grouping: directed grouping is added if the candidate with it is eligible and its mean top-3
   root-cause accuracy is at least 0.02 higher than without it.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

BASE = "rolling_z_bwi_x1.5"
VOLUME = {"": 0, "vsr": 1, "vsw": 1, "vsrw": 2}
MIN_RECALL = 0.90
MIN_PRECISION = 0.85
MAX_FALSE_INCIDENTS = 0.60
MIN_TOP3_GAIN = 0.02


def name(volume: str, own: bool, dg: bool) -> str:
    return BASE + (f"_{volume}" if volume else "") + ("_own" if own else "") + ("_dg" if dg else "")


def main(paths: list[str]) -> None:
    runs = []
    for path in paths:
        results = json.loads(Path(path).read_text(encoding="utf-8"))["results"]
        runs.append({e["config"]: e for e in results})

    def stats(config: str) -> dict[str, float] | None:
        if any(config not in r for r in runs):
            return None
        entries = [r[config] for r in runs]
        n = len(entries)
        return {
            "min_recall": min(e["recall"] for e in entries),
            "precision": sum(e["alert_precision"] for e in entries) / n,
            "false_incidents": sum(e["false_incidents_per_day"] for e in entries) / n,
            "top3": sum(e["rca"]["evidence"]["top3"] for e in entries) / n,
            "volume": sum(e["per_kind"].get("volume_drop", {}).get("detected", 0) for e in entries),
            "volume_faults": sum(e["per_kind"].get("volume_drop", {}).get("faults", 0) for e in entries),
        }

    def eligible(s: dict[str, float] | None) -> bool:
        return (
            s is not None
            and s["min_recall"] >= MIN_RECALL
            and s["precision"] >= MIN_PRECISION
            and s["false_incidents"] <= MAX_FALSE_INCIDENTS
        )

    candidates = [(v, own) for v in VOLUME for own in (False, True) if v or not own]
    header = ("candidate", "min recall", "precision", "false inc/d", "top-3", "volume")
    print(f"{header[0]:34} " + " ".join(f"{h:>11}" for h in header[1:]))
    table = {}
    for v, own in candidates:
        for dg in (False, True):
            s = stats(name(v, own, dg))
            table[(v, own, dg)] = s
            if s is None:
                continue
            row = (s["min_recall"], s["precision"], s["false_incidents"], s["top3"])
            volume = f"{int(s['volume'])}/{int(s['volume_faults'])}"
            mark = "eligible" if eligible(s) else "-"
            print(f"{name(v, own, dg):34} " + " ".join(f"{x:11.3f}" for x in row) + f" {volume:>11}  {mark}")
    pool = [(v, own) for v, own in candidates if eligible(table[(v, own, False)])]
    if pool:

        def key(c: tuple[str, bool]) -> tuple[float, float, int, bool]:
            s = table[(c[0], c[1], False)] or {}
            return (-s.get("volume", 0.0), -round(s.get("precision", 0.0), 3), VOLUME[c[0]], c[1])

        volume, own = min(pool, key=key)
    else:
        volume, own = "", False
    without, with_dg = table[(volume, own, False)], table[(volume, own, True)]
    directed = (
        without is not None
        and with_dg is not None
        and eligible(with_dg)
        and with_dg["top3"] - without["top3"] >= MIN_TOP3_GAIN
    )
    print(
        f"selected: {name(volume, own, directed)} (volume detectors {volume or 'none'}, "
        f"own thresholds {own}, directed grouping {directed})"
    )


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    main(sys.argv[1:])
