"""Trial 31 selection rule, fixed before ``tune18`` is scored (docs/research/TRIALS.md, trial 31).

Usage: python scripts/select_trial31.py <dir> <camp> [<camp> ...]

``<dir>`` holds the files ``scripts/score_trial31.py`` writes per campaign: ``rca-<camp>-trial31.json``
(rank of the true root cause without ``EXPLAIN_AWAY_FAILED_TASK``, ``base``, and with it, ``new``),
``recovery-<camp>-trial31.json`` (rule planner outcome under composite and strict scoring) and
``detect-<camp>-trial31.json``.

Pooled over every given campaign, the change is adopted only if

- faults with the root cause in the top 3 rise,
- faults with the root cause ranked first do not fall,
- detection is unchanged (detected faults, alerts and incidents),
- composite correct recovery decisions do not fall,
- composite unwarranted changes do not rise and strict unwarranted changes do not rise.

Top 3 on overlapping faults and strict correct decisions are reported.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any


def _load(folder: Path, kind: str, camp: str) -> Any:
    return json.loads((folder / f"{kind}-{camp}-trial31.json").read_text(encoding="utf-8"))


def _within(rank: int | None, k: int) -> bool:
    return rank is not None and rank <= k


def decide(rca: list[dict[str, Any]], rec: list[dict[str, Any]], detect: list[dict[str, Any]]) -> bool:
    detected = [r for r in rca if r["detected"]]
    top = {(n, k): sum(_within(r[n], k) for r in detected) for n in ("base", "new") for k in (1, 3)}
    count = {key: Counter(r[key] for r in rec) for key in ("base", "new", "base_strict", "new_strict")}
    same_detection = all(d["base"] == d["new"] for d in detect)
    return (
        top[("new", 3)] > top[("base", 3)]
        and top[("new", 1)] >= top[("base", 1)]
        and same_detection
        and count["new"]["correct"] >= count["base"]["correct"]
        and count["new"]["unwarranted_change"] <= count["base"]["unwarranted_change"]
        and count["new_strict"]["unwarranted_change"] <= count["base_strict"]["unwarranted_change"]
    )


def main(folder: Path, camps: list[str]) -> None:
    rca = [r for c in camps for r in _load(folder, "rca", c)]
    rec = [r for c in camps for r in _load(folder, "recovery", c)]
    detect = [_load(folder, "detect", c) for c in camps]
    detected = [r for r in rca if r["detected"]]
    for name in ("base", "new"):
        c = Counter(r[name] for r in rec)
        s = Counter(r[f"{name}_strict"] for r in rec)
        overlap = [r for r in detected if r["overlapping"]]
        first = sum(_within(r[name], 1) for r in detected)
        top3 = sum(_within(r[name], 3) for r in detected)
        top3_overlap = sum(_within(r[name], 3) for r in overlap)
        print(
            f"{name}: detected {len(detected)} of {len(rca)}; first {first}, top 3 {top3} "
            f"(overlapping {top3_overlap} of {len(overlap)}); planner correct {c['correct']}, "
            f"unwarranted {c['unwarranted_change']}; strict correct {s['correct']}, "
            f"unwarranted {s['unwarranted_change']}; false incidents "
            f"{sum(d[name]['false_incidents'] for d in detect)}"
        )
    for r in detected:
        if _within(r["base"], 1) != _within(r["new"], 1) or _within(r["base"], 3) != _within(r["new"], 3):
            print(f"  rank {r['fault']}: {r['base']} -> {r['new']}")
    for r in rec:
        if r["base"] != r["new"] or r["base_strict"] != r["new_strict"]:
            print(f"  plan {r['fault']}: {r['base']}/{r['base_strict']} -> {r['new']}/{r['new_strict']}")
    print("ADOPT" if decide(rca, rec, detect) else "reject")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    main(Path(sys.argv[1]), sys.argv[2:])
