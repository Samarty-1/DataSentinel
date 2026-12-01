"""Trial 20 selection rule, fixed before ``tune9`` is generated (docs/research/TRIALS.md, trial 20).

Usage: python scripts/select_trial20.py <dir> <camp> [<camp> ...]

``<dir>`` holds ``rca-<camp>-trial20.json``: for every detected fault, the rank of its true root
cause with the round-8 ranker (``r8``) and with ``EXPLAIN_AWAY_INFRA`` (``x``). The change is
adopted if, over every given campaign, more faults enter the top 3 than leave it, and no fault's
top-1 result changes.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def main(folder: Path, camps: list[str]) -> None:
    enter = leave = top1_changed = faults = 0
    for camp in camps:
        for row in json.loads((folder / f"rca-{camp}-trial20.json").read_text(encoding="utf-8")):
            before, after = row["r8"], row["x"]
            faults += 1
            enter += before > 3 >= after
            leave += after > 3 >= before
            top1_changed += (before == 1) != (after == 1)
    adopted = enter > leave and top1_changed == 0
    print(f"{faults} detected faults: {enter} enter the top 3, {leave} leave it, "
          f"{top1_changed} top-1 changes -> {'ADOPT' if adopted else 'reject'}")  # fmt: skip


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    main(Path(sys.argv[1]), sys.argv[2:])
