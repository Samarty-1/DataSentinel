"""Trial 28 selection rule, fixed before ``tune15`` is scored (docs/research/TRIALS.md, trial 28).

Usage: python scripts/select_trial28.py <dir> <camp> [<camp> ...]

``<dir>`` holds, per campaign,

- ``rca-<camp>-trial28.json``: one row per fault with ``detected`` and the evidence ranker's rank of
  the true root cause without the change (``base``, the round-14 system) and with
  ``WAITING_IS_NOT_LATENCY`` (``new``), ``null`` when it is not ranked;
- ``recovery-<camp>-trial28.json``: one row per fault with the rule planner's outcome given each
  ranking, under composite scoring (``base``, ``new``) and strict scoring (``base_strict``,
  ``new_strict``).

Pooled over every given campaign, the change is adopted if

- faults whose root cause is ranked first rise,
- faults with the root cause in the top 3 fall by at most one,
- detected faults are unchanged (detection does not use the ranker),
- composite correct recovery decisions do not fall and composite unwarranted changes do not rise.

Strict planner scoring is reported, not used.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any


def _rows(folder: Path, kind: str, camps: list[str]) -> list[dict[str, Any]]:
    return [
        r
        for c in camps
        for r in json.loads((folder / f"{kind}-{c}-trial28.json").read_text(encoding="utf-8"))
    ]


def _within(rank: int | None, k: int) -> bool:
    return rank is not None and rank <= k


def main(folder: Path, camps: list[str]) -> None:
    rca = _rows(folder, "rca", camps)
    rec = _rows(folder, "recovery", camps)
    detected = [r for r in rca if r["detected"]]
    top = {(name, k): sum(_within(r[name], k) for r in detected) for name in ("base", "new") for k in (1, 3)}
    count = {key: Counter(r[key] for r in rec) for key in ("base", "new", "base_strict", "new_strict")}
    missed = {name: count[name]["missed"] for name in ("base", "new")}
    adopted = (
        top[("new", 1)] > top[("base", 1)]
        and top[("new", 3)] >= top[("base", 3)] - 1
        and missed["new"] == missed["base"]
        and count["new"]["correct"] >= count["base"]["correct"]
        and count["new"]["unwarranted_change"] <= count["base"]["unwarranted_change"]
    )
    for name in ("base", "new"):
        c, s = count[name], count[f"{name}_strict"]
        print(
            f"{name}: {len(detected)} detected of {len(rca)}; root cause first {top[(name, 1)]}, "
            f"top 3 {top[(name, 3)]}; planner {len(rec)} faults, correct {c['correct']}, "
            f"unwarranted {c['unwarranted_change']}, wrong {c['wrong']}, missed {c['missed']}; "
            f"strict correct {s['correct']}, unwarranted {s['unwarranted_change']}"
        )
    for r in detected:
        if _within(r["base"], 1) != _within(r["new"], 1) or _within(r["base"], 3) != _within(r["new"], 3):
            print(f"  rank {r['fault']}: {r['base']} -> {r['new']}")
    for r in rec:
        if r["base"] != r["new"]:
            print(f"  plan {r['fault']}: {r['base']} -> {r['new']}")
    print("ADOPT" if adopted else "reject")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    main(Path(sys.argv[1]), sys.argv[2:])
