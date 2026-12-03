"""Trial 30 selection rule, fixed before ``tune16`` is scored (docs/research/TRIALS.md, trial 30).

Usage: python scripts/select_trial30.py <dir> <camp> [<camp> ...]

``<dir>`` holds, per campaign, ``detect-<camp>-trial30.json`` (the primary detector's counts
without the change, ``base``, and with ``INHIBIT_QUEUE_WAIT``, ``new``: faults, detected, alerts,
true alerts ``tp``, incidents, false incidents, causes ranked first ``top1`` and in the top 3
``top3``) and ``recovery-<camp>-trial30.json`` (one row per fault with the rule planner's outcome
``base`` and ``new`` under composite scoring, and ``base_strict``/``new_strict``). Pooled over every
given campaign, the change is adopted if

- pooled alert precision rises,
- at most one fault fewer is detected,
- at most one detected fault fewer has its cause in the top 3,
- false incidents do not rise,
- composite correct recovery decisions do not fall, and
- composite unwarranted changes do not rise.

Strict scoring is reported.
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


def decisions(rows: list[dict[str, str]], key: str) -> dict[str, int]:
    return {
        "correct": sum(r[key] == "correct" for r in rows),
        "unwarranted": sum(r[key] == "unwarranted_change" for r in rows),
    }


def adopt(
    base: dict[str, float], new: dict[str, float], plan_base: dict[str, int], plan_new: dict[str, int]
) -> bool:
    return (
        new["precision"] > base["precision"]
        and new["detected"] >= base["detected"] - 1
        and new["top3"] >= base["top3"] - 1
        and new["false_incidents"] <= base["false_incidents"]
        and plan_new["correct"] >= plan_base["correct"]
        and plan_new["unwarranted"] <= plan_base["unwarranted"]
    )


def main(folder: Path, camps: list[str]) -> None:
    det = [json.loads((folder / f"detect-{c}-trial30.json").read_text(encoding="utf-8")) for c in camps]
    rec = [
        r
        for c in camps
        for r in json.loads((folder / f"recovery-{c}-trial30.json").read_text(encoding="utf-8"))
    ]
    base, new = pooled([d["base"] for d in det]), pooled([d["new"] for d in det])
    for name, p in (("base", base), ("new", new)):
        print(
            f"{name}: {p['faults']:.0f} faults, detected {p['detected']:.0f}, "
            f"precision {p['precision']:.4f}, false incidents {p['false_incidents']:.0f}, "
            f"top-1 {p['top1']:.0f}, top-3 {p['top3']:.0f}"
        )
    plan = {k: decisions(rec, k) for k in ("base", "new", "base_strict", "new_strict")}
    for name in ("base", "new"):
        comp, strict = plan[name], plan[name + "_strict"]
        print(
            f"{name} planner: composite correct {comp['correct']}, unwarranted {comp['unwarranted']}; "
            f"strict correct {strict['correct']}, unwarranted {strict['unwarranted']}"
        )
    print("ADOPT" if adopt(base, new, plan["base"], plan["new"]) else "reject")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    main(Path(sys.argv[1]), sys.argv[2:])
