"""Trial 19 selection rule, fixed before ``tune8`` is scored (docs/research/TRIALS.md, trial 19).

Usage: python scripts/select_trial19.py <dir> <camp> [<camp> ...]

``<dir>`` holds ``recovery-<camp>-trial19-<variant>.json`` for every campaign: ``r7`` (the round-7
rule planner), ``c`` (CATCH_UP: a crashed task's catch-up batch does not block its rerun) and ``r``
(RECHECK: a source shortfall is re-checked 18 h after the incident starts). Each change is judged
on its own against ``r7``, over every given campaign:

1. Count the decisions it turns from wrong to correct (gains), correct to not correct (losses), and
   the unwarranted changes it adds (unwarranted after minus before).
2. It is adopted if gains - losses > 0 and gains - losses >= 2 x added unwarranted changes.

Detection is not changed in round 8, so no detection candidate is selected. The planned-event
calendar has no effect on campaigns without a declared calendar and is judged on the stress suite.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

VARIANTS = {"c": "CATCH_UP", "r": "RECHECK"}


def main(folder: Path, camps: list[str]) -> None:
    def rows(camp: str, variant: str) -> dict[str, str]:
        path = folder / f"recovery-{camp}-trial19-{variant}.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        return {r["fault"]: r["outcome"] for r in data["rows"]}

    for variant, flag in VARIANTS.items():
        gains = losses = unwarranted = 0
        for camp in camps:
            base, new = rows(camp, "r7"), rows(camp, variant)
            for fault, before in base.items():
                after = new[fault]
                gains += before != "correct" and after == "correct"
                losses += before == "correct" and after != "correct"
                unwarranted += (after == "unwarranted_change") - (before == "unwarranted_change")
        net = gains - losses
        adopted = net > 0 and net >= 2 * unwarranted
        print(f"{flag:9} gains {gains:3} losses {losses:3} net {net:+3} added unwarranted {unwarranted:+3}"
              f" -> {'ADOPT' if adopted else 'reject'}")  # fmt: skip


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    main(Path(sys.argv[1]), sys.argv[2:])
