"""Experiment tracking: every evaluated configuration is a run with its parameters, data and code.

The trial log in ``docs/research/TRIALS.md`` is the narrative; this is the complete machine record,
so the number of configurations tried (and therefore the selection effect) is never under-counted.
"""

from __future__ import annotations

import json
import subprocess
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from datasentinel import __version__
from datasentinel.mlops.store import MLOpsStore, dumps, now_iso


def code_version() -> dict[str, Any]:
    """Package version and, when run from a git checkout, the commit and whether it was dirty."""
    out: dict[str, Any] = {"package": __version__}
    root = Path(__file__).resolve().parents[3]
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"],  # noqa: S607
            cwd=root,
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"],  # noqa: S607
            cwd=root,
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return out
    out["commit"] = commit
    out["dirty"] = bool(dirty)
    return out


@dataclass
class Run:
    run_id: str
    experiment: str
    name: str
    params: dict[str, Any]
    data: dict[str, Any]
    metrics: dict[str, Any] = field(default_factory=dict)

    def log_metrics(self, **metrics: Any) -> None:
        self.metrics.update(metrics)


class Tracker:
    def __init__(self, store: MLOpsStore) -> None:
        self.store = store

    @contextmanager
    def run(self, experiment: str, name: str, params: dict[str, Any], data: dict[str, Any]) -> Generator[Run]:
        run = Run(f"run-{uuid.uuid4().hex[:16]}", experiment, name, dict(params), dict(data))
        with self.store.tx() as conn:
            conn.execute(
                "INSERT INTO runs VALUES (?, ?, ?, ?, NULL, 'running', ?, '{}', ?, ?)",
                (
                    run.run_id,
                    experiment,
                    name,
                    now_iso(),
                    dumps(run.params),
                    dumps(run.data),
                    dumps(code_version()),
                ),
            )
        status = "failed"
        try:
            yield run
            status = "finished"
        finally:
            with self.store.tx() as conn:
                conn.execute(
                    "UPDATE runs SET finished_at = ?, status = ?, metrics = ? WHERE run_id = ?",
                    (now_iso(), status, dumps(run.metrics), run.run_id),
                )

    def runs(self, experiment: str | None = None) -> list[dict[str, Any]]:
        if experiment:
            rows = self.store.query(
                "SELECT * FROM runs WHERE experiment = ? ORDER BY started_at", (experiment,)
            )
        else:
            rows = self.store.query("SELECT * FROM runs ORDER BY started_at")
        out = []
        for r in rows:
            item = dict(r)
            for key in ("params", "metrics", "data", "code"):
                item[key] = json.loads(item[key])
            out.append(item)
        return out
