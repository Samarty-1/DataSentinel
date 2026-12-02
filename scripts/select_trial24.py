"""Trial 24 selection rule, fixed before ``tune13`` is scored (docs/research/TRIALS.md, trial 24).

Usage: python scripts/select_trial24.py <dir> <camp> [<camp> ...]

``<dir>`` holds ``recovery-<camp>-trial24.json``: one row per fault with the rule planner's outcome
without the change (``base``, round 12) and with ``EXTEND_SHORTFALL`` (``ext``), under composite
scoring and strict scoring (``base_strict``, ``ext_strict``). Pooled over every given campaign, the
change is adopted if

- composite correct decisions rise,
- composite unwarranted changes do not rise,
- strict correct decisions do not fall, and
- strict unwarranted changes do not rise.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path


def main(folder: Path, camps: list[str]) -> None:
    rows = [
        r
        for c in camps
        for r in json.loads((folder / f"recovery-{c}-trial24.json").read_text(encoding="utf-8"))
    ]
    count = {key: Counter(r[key] for r in rows) for key in ("base", "ext", "base_strict", "ext_strict")}
    adopted = (
        count["ext"]["correct"] > count["base"]["correct"]
        and count["ext"]["unwarranted_change"] <= count["base"]["unwarranted_change"]
        and count["ext_strict"]["correct"] >= count["base_strict"]["correct"]
        and count["ext_strict"]["unwarranted_change"] <= count["base_strict"]["unwarranted_change"]
    )
    for name in ("base", "ext"):
        c, s = count[name], count[f"{name}_strict"]
        print(
            f"{name}: {len(rows)} faults, correct {c['correct']}, unwarranted {c['unwarranted_change']}, "
            f"wrong {c['wrong']}, missed {c['missed']}; strict correct {s['correct']}, "
            f"unwarranted {s['unwarranted_change']}"
        )
    changed = [r for r in rows if r["base"] != r["ext"]]
    for r in changed:
        print(f"  {r['fault']}: {r['base']} -> {r['ext']}")
    print("ADOPT" if adopted else "reject")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    main(Path(sys.argv[1]), sys.argv[2:])
