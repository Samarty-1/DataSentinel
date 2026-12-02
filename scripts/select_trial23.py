"""Trial 23 selection rule, fixed before ``tune12`` is scored (docs/research/TRIALS.md, trial 23).

Usage: python scripts/select_trial23.py <dir> <camp> [<camp> ...]

``<dir>`` holds ``detect-<camp>-trial23.json``: the primary detector's figures on one campaign
without the change (``base``, round 11) and with ``INHIBIT_PARENT_UPSTREAM`` (``inh``): faults,
detected, alerts, alert_precision, incidents, incident_precision, false_incidents_per_day, top1,
top3. Pooled over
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
    data = [json.loads((folder / f"detect-{c}-trial23.json").read_text(encoding="utf-8")) for c in camps]
    base = pooled([d["base"] for d in data])
    inh = pooled([d["inh"] for d in data])
    adopted = (
        inh["precision"] > base["precision"]
        and inh["detected"] >= base["detected"] - 1
        and inh["top3"] >= base["top3"] - 1
        and inh["false_incidents"] <= base["false_incidents"]
    )
    for name, p in (("base", base), ("inh", inh)):
        print(
            f"{name}: {p['faults']} faults, detected {p['detected']}, precision {p['precision']:.3f}, "
            f"false incidents {p['false_incidents']}, top-1 {p['top1']}, top-3 {p['top3']}"
        )
    print("ADOPT" if adopted else "reject")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    main(Path(sys.argv[1]), sys.argv[2:])
