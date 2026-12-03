"""Trial 29 selection rule, fixed before ``tune16`` is scored (docs/research/TRIALS.md, trial 29).

Usage: python scripts/select_trial29.py <dir> <camp> [<camp> ...]

``<dir>`` holds, per campaign,

- ``detect-<camp>-trial29.json``: the primary detector's counts without the change (``base``, the
  round-15 grouping) and with ``SPLIT_OVERLAPS`` (``new``): faults, detected, alerts, true alerts
  (``tp``), incidents, false incidents, and detected faults whose cause is ranked first (``top1``) or
  in the top 3 (``top3``), also on overlapping faults (``ov_detected``, ``ov_top1``, ``ov_top3``);
- ``recovery-<camp>-trial29.json``: one row per fault with the rule planner's outcome without
  (``base``) and with (``new``) the change, under composite and strict (``*_strict``) scoring.

Pooled over every given campaign, the change is adopted if

- faults whose cause is ranked first rise,
- at most one detected fault fewer has its cause in the top 3,
- at most one fault fewer is detected,
- false incidents rise by at most 5 %,
- composite correct planner decisions do not fall, and
- composite unwarranted changes do not rise.

Strict planner scoring is reported.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

COUNTS = ("faults", "detected", "alerts", "tp", "incidents", "false_incidents", "top1", "top3")
OVERLAP = ("ov_detected", "ov_top1", "ov_top3")


def pooled(rows: list[dict[str, int]]) -> dict[str, float]:
    out: dict[str, float] = {k: sum(r[k] for r in rows) for k in (*COUNTS, *OVERLAP)}
    out["precision"] = out["tp"] / out["alerts"]
    return out


def planner(rows: list[dict[str, str]], key: str) -> dict[str, int]:
    return {
        "correct": sum(r[key] == "correct" for r in rows),
        "unwarranted": sum(r[key] == "unwarranted_change" for r in rows),
        "strict_correct": sum(r[f"{key}_strict"] == "correct" for r in rows),
        "strict_unwarranted": sum(r[f"{key}_strict"] == "unwarranted_change" for r in rows),
    }


def adopt(base: dict[str, float], new: dict[str, float], pb: dict[str, int], pn: dict[str, int]) -> bool:
    return (
        new["top1"] > base["top1"]
        and new["top3"] >= base["top3"] - 1
        and new["detected"] >= base["detected"] - 1
        and new["false_incidents"] <= 1.05 * base["false_incidents"]
        and pn["correct"] >= pb["correct"]
        and pn["unwarranted"] <= pb["unwarranted"]
    )


def main(folder: Path, camps: list[str]) -> None:
    det = [json.loads((folder / f"detect-{c}-trial29.json").read_text(encoding="utf-8")) for c in camps]
    rec = [
        row
        for c in camps
        for row in json.loads((folder / f"recovery-{c}-trial29.json").read_text(encoding="utf-8"))
    ]
    base, new = pooled([d["base"] for d in det]), pooled([d["new"] for d in det])
    pb, pn = planner(rec, "base"), planner(rec, "new")
    for name, p, q in (("base", base, pb), ("new", new, pn)):
        print(
            f"{name}: {p['faults']:.0f} faults, detected {p['detected']:.0f}, "
            f"precision {p['precision']:.4f}, false incidents {p['false_incidents']:.0f}, "
            f"top-1 {p['top1']:.0f}, top-3 {p['top3']:.0f} "
            f"(overlapping {p['ov_top3']:.0f} of {p['ov_detected']:.0f}); planner correct {q['correct']}, "
            f"unwarranted {q['unwarranted']}; strict {q['strict_correct']} / {q['strict_unwarranted']}"
        )
    for row in rec:
        if row["base"] != row["new"]:
            print(f"  {row['fault']}: {row['base']} -> {row['new']}")
    print("ADOPT" if adopt(base, new, pb, pn) else "reject")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    main(Path(sys.argv[1]), sys.argv[2:])
