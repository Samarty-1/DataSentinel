"""Trial 32 selection rule, fixed before ``tune18`` is scored (docs/research/TRIALS.md, trial 32).

Usage: python scripts/select_trial32.py <dir> <camp> [<camp> ...]

``<dir>`` holds ``recovery-<camp>-trial32.json``: one row per fault with the rule planner's outcome
under each variant, keyed by the flags switched on: ``base`` (the round-17 planner), ``B``
(``RECHECK_REQUIRES_BURST``, round 17's recovery candidate, re-tested), ``U``
(``UPSTREAM_UNEXPLAINED``) and ``BU``. Each key ``k`` has ``k`` (composite
scoring), ``k_strict`` (most invasive step only), ``k_attr`` (target-attributed scoring) and
``k_utargets`` (the plan's mutating targets that no fault in the incident warrants) with ``k_pid``
(its plan id).

A variant passes against ``base``, pooled over every given campaign, if

- composite correct decisions rise,
- composite unwarranted changes do not rise,
- strict correct decisions do not fall,
- strict unwarranted changes do not rise,
- target-attributed correct decisions do not fall, and
- distinct unwarranted plan targets do not rise.

Each flag is judged alone. The flags that pass are adopted together if their combination also
passes; otherwise the single passing flag with the most composite correct decisions (ties: B, then
U) is adopted. No flag passing means both stay off.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

FLAGS = {"B": "RECHECK_REQUIRES_BURST", "U": "UPSTREAM_UNEXPLAINED"}
VARIANTS = ("base", "B", "U", "BU")


def tally(rows: list[dict], key: str) -> dict[str, int]:
    c, s, a = (Counter(r[k] for r in rows) for k in (key, f"{key}_strict", f"{key}_attr"))
    targets = {
        (r[f"{key}_pid"], *t) for r in rows if r[key] != "missed" for t in r.get(f"{key}_utargets") or []
    }
    return {
        "correct": c["correct"],
        "unwarranted": c["unwarranted_change"],
        "strict_correct": s["correct"],
        "strict_unwarranted": s["unwarranted_change"],
        "attributed_correct": a["correct"],
        "unwarranted_targets": len(targets),
    }


def passes(new: dict[str, int], old: dict[str, int]) -> bool:
    return (
        new["correct"] > old["correct"]
        and new["unwarranted"] <= old["unwarranted"]
        and new["strict_correct"] >= old["strict_correct"]
        and new["strict_unwarranted"] <= old["strict_unwarranted"]
        and new["attributed_correct"] >= old["attributed_correct"]
        and new["unwarranted_targets"] <= old["unwarranted_targets"]
    )


def select(rows: list[dict]) -> str:
    """The adopted variant's key (``base`` if no flag passes)."""
    t = {v: tally(rows, v) for v in VARIANTS}
    single = [f for f in FLAGS if passes(t[f], t["base"])]
    if not single:
        return "base"
    joint = "".join(single)
    if len(single) == 1 or passes(t[joint], t["base"]):
        return joint
    return max(single, key=lambda f: (t[f]["correct"], -"BU".index(f)))


def main(folder: Path, camps: list[str]) -> None:
    rows = [
        r
        for c in camps
        for r in json.loads((folder / f"recovery-{c}-trial32.json").read_text(encoding="utf-8"))
    ]
    for v in VARIANTS:
        print(f"{v:4}: {len(rows)} faults, " + ", ".join(f"{k} {n}" for k, n in tally(rows, v).items()))
    chosen = select(rows)
    for r in rows:
        if any(r[f"{chosen}{s}"] != r[f"base{s}"] for s in ("", "_strict", "_attr")):
            print(
                f"  {r['fault']}: {r['base']} -> {r[chosen]} (strict {r['base_strict']} -> "
                f"{r[f'{chosen}_strict']}, attributed {r['base_attr']} -> {r[f'{chosen}_attr']})"
            )
    flags = [FLAGS[f] for f in chosen if f in FLAGS] if chosen != "base" else []
    print("ADOPT " + " ".join(flags) if flags else "reject all")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    main(Path(sys.argv[1]), sys.argv[2:])
