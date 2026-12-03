"""Trial 26 selection rule, fixed before ``tune14`` is scored (docs/research/TRIALS.md, trial 26).

Usage: python scripts/select_trial26.py <dir> <camp> [<camp> ...]

``<dir>`` holds ``recovery-<camp>-trial26.json``: one row per fault with the rule planner's outcome
under every combination of the three round-14 flags, keyed by the flags switched on: ``base`` (none,
the round-13 planner), ``T`` (``TASK_TIMING``), ``L`` (``PRE_LEVEL``), ``S`` (``TASK_SOURCE``),
``TL``, ``TS``, ``LS`` and ``TLS``; each key also has ``<key>_strict`` (scored without credit for a
repair plan's escalate step).

Each flag is judged on its own against ``base``, pooled over every given campaign, and passes if

- composite correct decisions rise,
- composite unwarranted changes do not rise,
- strict correct decisions do not fall, and
- strict unwarranted changes do not rise.

The flags that pass are adopted together if their combination passes the same test against
``base``; otherwise only the single passing flag with the most composite correct decisions (ties: T,
then L, then S) is adopted.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

FLAGS = {"T": "TASK_TIMING", "L": "PRE_LEVEL", "S": "TASK_SOURCE"}
COMBOS = ("base", "T", "L", "S", "TL", "TS", "LS", "TLS")


def passes(count: dict[str, Counter[str]], key: str) -> bool:
    new, old = count[key], count["base"]
    new_s, old_s = count[f"{key}_strict"], count["base_strict"]
    return (
        new["correct"] > old["correct"]
        and new["unwarranted_change"] <= old["unwarranted_change"]
        and new_s["correct"] >= old_s["correct"]
        and new_s["unwarranted_change"] <= old_s["unwarranted_change"]
    )


def select(rows: list[dict[str, str]]) -> str:
    """The adopted combination's key (``base`` if no flag passes)."""
    count = {k: Counter(r[k] for r in rows) for c in COMBOS for k in (c, f"{c}_strict")}
    single = [f for f in FLAGS if passes(count, f)]
    if not single:
        return "base"
    joint = "".join(single)
    if len(single) == 1 or passes(count, joint):
        return joint
    return max(single, key=lambda f: (count[f]["correct"], -"TLS".index(f)))


def main(folder: Path, camps: list[str]) -> None:
    rows = [
        r
        for c in camps
        for r in json.loads((folder / f"recovery-{c}-trial26.json").read_text(encoding="utf-8"))
    ]
    for key in COMBOS:
        c, s = Counter(r[key] for r in rows), Counter(r[f"{key}_strict"] for r in rows)
        print(
            f"{key:4}: {len(rows)} faults, correct {c['correct']}, unwarranted {c['unwarranted_change']}, "
            f"wrong {c['wrong']}, missed {c['missed']}; strict correct {s['correct']}, "
            f"unwarranted {s['unwarranted_change']}"
        )
    chosen = select(rows)
    for r in rows:
        if r[chosen] != r["base"] or r[f"{chosen}_strict"] != r["base_strict"]:
            strict = f"{r['base_strict']} -> {r[f'{chosen}_strict']}"
            print(f"  {r['fault']}: {r['base']} -> {r[chosen]} (strict {strict})")
    flags = [FLAGS[f] for f in chosen if f in FLAGS] if chosen != "base" else []
    print("ADOPT " + " ".join(flags) if flags else "reject all")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    main(Path(sys.argv[1]), sys.argv[2:])
