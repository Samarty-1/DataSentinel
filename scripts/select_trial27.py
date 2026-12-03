"""Trial 27 selection rule, fixed before ``tune15`` is scored (docs/research/TRIALS.md, trial 27).

Usage: python scripts/select_trial27.py <dir> <camp> [<camp> ...]

``<dir>`` holds ``detect-<camp>-trial27.json``: the primary detector's counts on one campaign
without the change (``base``, round 14) and with ``SAME_HOUR_GATE`` (``new``): faults, detected,
alerts, true alerts (``tp``), incidents, false incidents, and detected faults whose cause is ranked
first (``top1``) or in the top 3 (``top3``). Pooled over every given campaign, the change is
adopted if

- pooled alert precision rises,
- at most one fault fewer is detected,
- at most one detected fault fewer has its cause in the top 3, and
- false incidents do not rise.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

COUNTS = ("faults", "detected", "alerts", "tp", "incidents", "false_incidents", "top1", "top3")


def pooled(rows: list[dict[str, int]]) -> dict[str, float]:
    out: dict[str, float] = {k: sum(r[k] for r in rows) for k in COUNTS}
    out["precision"] = out["tp"] / out["alerts"]
    return out


def adopt(base: dict[str, float], new: dict[str, float]) -> bool:
    return (
        new["precision"] > base["precision"]
        and new["detected"] >= base["detected"] - 1
        and new["top3"] >= base["top3"] - 1
        and new["false_incidents"] <= base["false_incidents"]
    )


def main(folder: Path, camps: list[str]) -> None:
    data = [json.loads((folder / f"detect-{c}-trial27.json").read_text(encoding="utf-8")) for c in camps]
    base = pooled([d["base"] for d in data])
    new = pooled([d["new"] for d in data])
    for name, p in (("base", base), ("new", new)):
        print(
            f"{name}: {p['faults']:.0f} faults, detected {p['detected']:.0f}, "
            f"precision {p['precision']:.4f}, false incidents {p['false_incidents']:.0f}, "
            f"top-1 {p['top1']:.0f}, top-3 {p['top3']:.0f}"
        )
    print("ADOPT" if adopt(base, new) else "reject")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    main(Path(sys.argv[1]), sys.argv[2:])
