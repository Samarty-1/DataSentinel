"""Trial 22 selection rule, fixed before ``tune11`` is scored (docs/research/TRIALS.md, trial 22).

Usage: python scripts/select_trial22.py <dir> <camp> [<camp> ...]

``<dir>`` holds ``detect-<camp>-trial22.json``: the primary detector's figures on one campaign
without the change (``base``) and with ``STEP_FLOOR`` (``step``): faults, detected, alerts,
alert_precision, incidents, incident_precision, false_incidents_per_day, top1, top3. Pooled over
every given campaign, the change is adopted if

- pooled alert precision rises,
- at most one fault fewer is detected,
- at most one detected fault fewer has its cause in the top 3, and
- false incidents (a count, pooled) do not rise.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def pooled(rows: list[dict[str, float]]) -> dict[str, float]:
    alerts = sum(r["alerts"] for r in rows)
    true_alerts = sum(r["alert_precision"] * r["alerts"] for r in rows)
    false_incidents = sum(r["incidents"] * (1 - r["incident_precision"]) for r in rows)
    return {
        "faults": sum(r["faults"] for r in rows),
        "detected": sum(r["detected"] for r in rows),
        "precision": true_alerts / alerts,
        "false_incidents": round(false_incidents),
        "top1": round(sum(r["top1"] * r["detected"] for r in rows)),
        "top3": round(sum(r["top3"] * r["detected"] for r in rows)),
    }


def main(folder: Path, camps: list[str]) -> None:
    data = [json.loads((folder / f"detect-{c}-trial22.json").read_text(encoding="utf-8")) for c in camps]
    base = pooled([d["base"] for d in data])
    step = pooled([d["step"] for d in data])
    adopted = (
        step["precision"] > base["precision"]
        and step["detected"] >= base["detected"] - 1
        and step["top3"] >= base["top3"] - 1
        and step["false_incidents"] <= base["false_incidents"]
    )
    for name, p in (("base", base), ("step", step)):
        print(
            f"{name}: {p['faults']} faults, detected {p['detected']}, precision {p['precision']:.3f}, "
            f"false incidents {p['false_incidents']}, top-1 {p['top1']}, top-3 {p['top3']}"
        )
    print("ADOPT" if adopted else "reject")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    main(Path(sys.argv[1]), sys.argv[2:])
