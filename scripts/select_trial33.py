"""Trial 33 selection rule, fixed before ``tune18`` is scored (docs/research/TRIALS.md, trial 33).

Usage: python scripts/select_trial33.py <dir> <camp> [<camp> ...]

``<dir>`` holds ``trial33-<camp>.json`` from ``scripts/score_trial33.py``: the primary system with
``FRESHNESS_FLOOR`` off (``base``) and on (``new``). Pooled over every given campaign (the seen
development campaigns plus ``tune18``), the floor is adopted only if

- false incidents fall,
- detected faults do not fall,
- faults with the root cause in the top 3 do not fall,
- composite correct recovery decisions do not fall,
- composite unwarranted changes do not rise, and
- strict unwarranted changes do not rise.

Otherwise ``FRESHNESS_FLOOR`` stays off.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any


def totals(results: list[dict[str, Any]]) -> dict[str, int]:
    return {
        "false_incidents": sum(r["false_incidents"] for r in results),
        "detected": sum(r["detected"] for r in results),
        "faults": sum(r["faults"] for r in results),
        "top3": sum(r["top3"] for r in results),
        "correct": sum(r["composite"].get("correct", 0) for r in results),
        "unwarranted": sum(r["composite"].get("unwarranted_change", 0) for r in results),
        "strict_correct": sum(r["strict"].get("correct", 0) for r in results),
        "strict_unwarranted": sum(r["strict"].get("unwarranted_change", 0) for r in results),
    }


def adopt(base: dict[str, int], new: dict[str, int]) -> bool:
    return (
        new["false_incidents"] < base["false_incidents"]
        and new["detected"] >= base["detected"]
        and new["top3"] >= base["top3"]
        and new["correct"] >= base["correct"]
        and new["unwarranted"] <= base["unwarranted"]
        and new["strict_unwarranted"] <= base["strict_unwarranted"]
    )


def main(folder: Path, camps: list[str]) -> None:
    data = [json.loads((folder / f"trial33-{c}.json").read_text(encoding="utf-8")) for c in camps]
    base, new = totals([d["base"] for d in data]), totals([d["new"] for d in data])
    for key in base:
        print(f"{key:20} {base[key]:6} -> {new[key]:6}")
    print("ADOPT FRESHNESS_FLOOR" if adopt(base, new) else "REJECT: FRESHNESS_FLOOR stays off")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    main(Path(sys.argv[1]), sys.argv[2:])
