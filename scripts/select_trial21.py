"""Trial 21 selection rule, fixed before ``tune10`` is scored (docs/research/TRIALS.md, trial 21).

Usage: python scripts/select_trial21.py <dir> <camp> [<camp> ...]

``<dir>`` holds ``recovery-<camp>-trial21.json``: for every fault, the rule planner's outcome
without the change (``base``, round-9 planner) and with ``SPLIT_REMAINDER`` (``q``, composite
scoring; ``q_strict``, scored by the plan's most invasive step as through round 9). The change is
adopted if, over every given campaign, more decisions become correct than stop being correct
(``net`` > 0), and the added unwarranted changes are at most half of ``net``. The strict figures are
printed but do not decide.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path


def main(folder: Path, camps: list[str]) -> None:
    n = 0
    tally: Counter[str] = Counter()
    for camp in camps:
        for row in json.loads((folder / f"recovery-{camp}-trial21.json").read_text(encoding="utf-8")):
            n += 1
            for col in ("base", "q", "q_strict"):
                tally[f"{col}:{row[col]}"] += 1
    net = tally["q:correct"] - tally["base:correct"]
    added = tally["q:unwarranted_change"] - tally["base:unwarranted_change"]
    net_strict = tally["q_strict:correct"] - tally["base:correct"]
    added_strict = tally["q_strict:unwarranted_change"] - tally["base:unwarranted_change"]
    adopted = net > 0 and 2 * added <= net
    print(
        f"{n} faults: correct {tally['base:correct']} -> {tally['q:correct']} (net {net:+d}), "
        f"unwarranted {tally['base:unwarranted_change']} -> {tally['q:unwarranted_change']} ({added:+d}) "
        f"-> {'ADOPT' if adopted else 'reject'}"
    )
    print(f"strict scoring (not deciding): net {net_strict:+d}, unwarranted {added_strict:+d}")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    main(Path(sys.argv[1]), sys.argv[2:])
