"""Model registry for fitted detector models.

A *model* here is a fitted :class:`~datasentinel.detection.AlertEngine` state: which detectors, the
calibration window, every threshold and the platform multiplier. Saving the state, rather than
refitting on demand, means the alerts an operator sees come from a model that was evaluated and
approved, and that a change of thresholds is a recorded event rather than a side effect of new data.

Stages: ``candidate`` (registered, not serving), ``champion`` (serving; at most one per name) and
``archived``. Promotion is a human decision: it needs an actor, a reason and evidence (normally the id
of the comparison run that supports it). Promoting an archived version is how a bad promotion is
rolled back. Every transition is kept.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from datasentinel.mlops.store import MLOpsStore, dumps, now_iso


class Stage(StrEnum):
    CANDIDATE = "candidate"
    CHAMPION = "champion"
    ARCHIVED = "archived"


@dataclass(frozen=True)
class ModelVersion:
    name: str
    version: int
    created_at: str
    run_id: str | None
    fingerprint: str
    description: str
    stage: Stage
    state: dict[str, Any]


def fingerprint(state: dict[str, Any]) -> str:
    return hashlib.sha256(dumps(state).encode()).hexdigest()[:16]


class ModelRegistry:
    def __init__(self, store: MLOpsStore) -> None:
        self.store = store

    def register(
        self, name: str, state: dict[str, Any], *, run_id: str | None = None, description: str = ""
    ) -> ModelVersion:
        fp = fingerprint(state)
        with self.store.tx() as conn:
            latest = conn.execute("SELECT max(version) FROM models WHERE name = ?", (name,)).scalar()
            version = int(latest or 0) + 1
            conn.execute(
                "INSERT INTO models VALUES (?, ?, ?, ?, ?, ?, ?)",
                (name, version, now_iso(), run_id, dumps(state), fp, description),
            )
            conn.execute(
                "INSERT INTO transitions (name, version, stage, at, actor, reason, evidence) "
                "VALUES (?, ?, ?, ?, 'system', 'registered', '{}')",
                (name, version, Stage.CANDIDATE.value, now_iso()),
            )
        return self.get(name, version)

    def promote(
        self, name: str, version: int, *, actor: str, reason: str, evidence: dict[str, Any]
    ) -> ModelVersion:
        if not actor.strip() or not reason.strip():
            raise ValueError("promotion needs an actor and a reason")
        if not evidence:
            raise ValueError("promotion needs evidence, for example the comparison run id")
        target = self.get(name, version)
        if target.stage is Stage.CHAMPION:
            raise ValueError(f"{name} v{version} is already the champion")
        current = self.champion(name)
        at = now_iso()
        with self.store.tx() as conn:
            if current is not None:
                conn.execute(
                    "INSERT INTO transitions (name, version, stage, at, actor, reason, evidence) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        name,
                        current.version,
                        Stage.ARCHIVED.value,
                        at,
                        actor,
                        f"replaced by v{version}",
                        dumps(evidence),
                    ),
                )
            conn.execute(
                "INSERT INTO transitions (name, version, stage, at, actor, reason, evidence) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (name, version, Stage.CHAMPION.value, at, actor, reason, dumps(evidence)),
            )
        return self.get(name, version)

    def archive(self, name: str, version: int, *, actor: str, reason: str) -> ModelVersion:
        if not actor.strip() or not reason.strip():
            raise ValueError("archiving needs an actor and a reason")
        self.get(name, version)
        with self.store.tx() as conn:
            conn.execute(
                "INSERT INTO transitions (name, version, stage, at, actor, reason, evidence) "
                "VALUES (?, ?, ?, ?, ?, ?, '{}')",
                (name, version, Stage.ARCHIVED.value, now_iso(), actor, reason),
            )
        return self.get(name, version)

    def _stage(self, name: str, version: int) -> Stage:
        rows = self.store.query(
            "SELECT stage FROM transitions WHERE name = ? AND version = ? ORDER BY id DESC LIMIT 1",
            (name, version),
        )
        return Stage(rows[0]["stage"]) if rows else Stage.CANDIDATE

    def get(self, name: str, version: int) -> ModelVersion:
        rows = self.store.query("SELECT * FROM models WHERE name = ? AND version = ?", (name, version))
        if not rows:
            raise KeyError(f"no model {name} v{version}")
        r = rows[0]
        return ModelVersion(
            name=r["name"],
            version=int(r["version"]),
            created_at=r["created_at"],
            run_id=r["run_id"],
            fingerprint=r["fingerprint"],
            description=r["description"],
            stage=self._stage(name, version),
            state=json.loads(r["state"]),
        )

    def versions(self, name: str) -> list[ModelVersion]:
        rows = self.store.query("SELECT version FROM models WHERE name = ? ORDER BY version", (name,))
        return [self.get(name, int(r["version"])) for r in rows]

    def champion(self, name: str) -> ModelVersion | None:
        champions = [v for v in self.versions(name) if v.stage is Stage.CHAMPION]
        if len(champions) > 1:  # pragma: no cover - promote() archives the previous champion
            raise RuntimeError(f"{name} has {len(champions)} champions")
        return champions[0] if champions else None

    def history(self, name: str) -> list[dict[str, Any]]:
        rows = self.store.query("SELECT * FROM transitions WHERE name = ? ORDER BY id", (name,))
        return [dict(r) | {"evidence": json.loads(r["evidence"])} for r in rows]
