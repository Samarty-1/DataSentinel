"""Control-plane API over one platform data directory.

Read endpoints need the viewer role, recovery submission/approval/execution the operator role, and
the emergency stop and model promotion the admin role. Incidents come from the registry's champion
detector model when one has been promoted; otherwise a model with the frozen primary configuration is
fitted on demand, exactly as the evaluation does.
"""

from __future__ import annotations

import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from datasentinel import __version__
from datasentinel.api.security import Caller, KeyRing, RateLimiter, Role, require
from datasentinel.core.clock import SystemClock
from datasentinel.core.config import Settings
from datasentinel.core.metrics import Telemetry
from datasentinel.detection import (
    PRIMARY_BATCH_WEIGHTING,
    PRIMARY_DETECTORS,
    PRIMARY_INCIDENTS_PER_DAY,
    PRIMARY_THRESHOLD_MULTIPLIER,
    PRIMARY_VOLUME_DETECTORS,
    PRIMARY_VOLUME_OWN_THRESHOLDS,
    AlertEngine,
    primary_inhibitions,
)
from datasentinel.detection.calendar import load_platform_series
from datasentinel.eventlog import SqliteEventLog
from datasentinel.incidents import PRIMARY_GROUPING, build_incidents
from datasentinel.lakehouse import Lakehouse
from datasentinel.lineage.graph import observed_lineage
from datasentinel.mlops import DETECTOR_MODEL, MLOpsStore, ModelRegistry, drift_report
from datasentinel.observability import assess_health
from datasentinel.orchestration import Orchestrator
from datasentinel.pipelines.dag import CONSUMERS, build_enterprise_dag, enterprise_dag
from datasentinel.pipelines.silver import CONTRACTS_DIR
from datasentinel.quality import QualityChecks, QualityRules
from datasentinel.rca import rank_root_causes
from datasentinel.recovery.operations import OPERATIONS, RecoveryContext
from datasentinel.recovery.plan import RecoveryPlan
from datasentinel.recovery.service import RecoveryService
from datasentinel.storage import OperationalStore
from datasentinel.stores import open_event_log, open_lakehouse


class Platform:
    """Handles on one data directory, opened lazily and shared by requests."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.store = OperationalStore(settings.operational_db_url)
        self._lock = threading.Lock()
        self._recovery: RecoveryService | None = None
        self._lakehouse: Lakehouse | None = None
        self._event_log: SqliteEventLog | None = None
        self._mlops: MLOpsStore | None = None

    @property
    def registry(self) -> ModelRegistry:
        with self._lock:
            if self._mlops is None:
                self._mlops = MLOpsStore(self.settings.mlops_target)
            return ModelRegistry(self._mlops)

    def detector(self, series: list[Any], calibration_days: int) -> tuple[AlertEngine, dict[str, Any]]:
        """The champion model if there is one, else the frozen primary configuration fitted now."""
        champion = self.registry.champion(DETECTOR_MODEL)
        if champion is not None:
            engine = AlertEngine.from_state(champion.state)
            return engine, {
                "source": "registry",
                "version": champion.version,
                "fingerprint": champion.fingerprint,
            }
        calibration_end = series[0].index[0].to_pydatetime() + timedelta(days=calibration_days)
        engine = AlertEngine(
            PRIMARY_DETECTORS,
            calibration_end=calibration_end,
            incidents_per_day=PRIMARY_INCIDENTS_PER_DAY,
            threshold_multiplier=PRIMARY_THRESHOLD_MULTIPLIER,
            batch_weighting=PRIMARY_BATCH_WEIGHTING,
            inhibitions=primary_inhibitions(),
            volume_detectors=PRIMARY_VOLUME_DETECTORS,
            volume_own_thresholds=PRIMARY_VOLUME_OWN_THRESHOLDS,
        )
        engine.fit(engine.score(series))
        return engine, {"source": "fitted on request", "version": None, "fingerprint": None}

    @property
    def lakehouse(self) -> Lakehouse:
        if self._lakehouse is None:
            self._lakehouse = open_lakehouse(self.settings)
        return self._lakehouse

    def recovery(self) -> RecoveryService:
        with self._lock:
            if self._recovery is None:
                self._event_log = open_event_log(self.settings)
                clock = SystemClock()
                pipelines = build_enterprise_dag(self._event_log, self.lakehouse, self.store, clock)
                ctx = RecoveryContext(
                    self.lakehouse,
                    self._event_log,
                    self.store,
                    Orchestrator(self.store, clock),
                    pipelines.dag,
                    clock,
                    sandbox_dag=enterprise_dag,
                )
                quality = QualityChecks(
                    self.lakehouse, QualityRules.load(CONTRACTS_DIR.parent / "rules.yaml")
                )
                self._recovery = RecoveryService(ctx, quality=quality)
            return self._recovery

    def close(self) -> None:
        if self._event_log is not None:
            self._event_log.close()
        if self._lakehouse is not None:
            self._lakehouse.close()
        if self._mlops is not None:
            self._mlops.close()
        self.store.close()


class Approval(BaseModel):
    approver: str


class Promotion(BaseModel):
    reason: str
    evidence: str


def create_app(
    settings: Settings,
    *,
    keys: KeyRing | None = None,
    per_minute: int = 120,
    dashboard_dir: Path | None = None,
) -> FastAPI:
    ring = keys or KeyRing.from_env()
    limiter = RateLimiter(per_minute)
    platform = Platform(settings)
    telemetry = Telemetry()
    viewer, operator, admin = (require(r, ring, limiter) for r in (Role.VIEWER, Role.OPERATOR, Role.ADMIN))

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        platform.close()

    app = FastAPI(title="DataSentinel", version=__version__, lifespan=lifespan)
    app.state.platform = platform

    _register_reads(app, platform, settings, telemetry, viewer)
    _register_recovery(app, platform, telemetry, viewer, operator, admin)
    _register_models(app, platform, viewer, admin)
    if dashboard_dir is not None and (dashboard_dir / "index.html").exists():
        # Mounted last so every /api route takes precedence over static files.
        app.mount("/", StaticFiles(directory=dashboard_dir, html=True), name="dashboard")
    return app


def _register_reads(
    app: FastAPI, platform: Platform, settings: Settings, telemetry: Telemetry, viewer: Any
) -> None:
    requests_total = telemetry.counter("api_requests_total", "API requests", ("endpoint",))

    @app.get("/api/version")
    def version() -> dict[str, str]:
        return {"version": __version__, "profile": settings.profile.value}

    @app.get("/metrics")
    def prometheus() -> Response:
        return Response(telemetry.exposition(), media_type="text/plain; version=0.0.4")

    @app.get("/api/health", dependencies=[viewer])
    def health() -> list[dict[str, Any]]:
        requests_total.labels(endpoint="health").inc()
        points = platform.store.metrics(since=None)
        if not points:
            return []
        at = points[-1].ts
        return [
            {
                "entity": node.entity,
                "status": node.status.value,
                "derived_score": node.score,
                "signals": [s.__dict__ | {"status": s.status.value} for s in node.signals],
                "measured_at": at.isoformat(),
            }
            for node in assess_health(platform.store, at)
        ]

    @app.get("/api/series", dependencies=[viewer])
    def series(entity: str, metric: str, since: datetime | None = None) -> list[dict[str, Any]]:
        requests_total.labels(endpoint="series").inc()
        return [
            {"ts": p.ts.isoformat(), "value": p.value} for p in platform.store.metrics(entity, metric, since)
        ]

    @app.get("/api/lineage", dependencies=[viewer])
    def lineage() -> dict[str, Any]:
        requests_total.labels(endpoint="lineage").inc()
        graph = observed_lineage(platform.store.runs(), CONSUMERS).graph
        return {
            "nodes": [{"id": n, "kind": d.get("kind")} for n, d in graph.nodes(data=True)],
            "edges": [
                {"source": u, "target": v, "provenance": d.get("source")}
                for u, v, d in graph.edges(data=True)
            ],
        }

    @app.get("/api/runs", dependencies=[viewer])
    def runs(task_id: str | None = None, limit: int = Query(default=200, le=5000)) -> list[dict[str, Any]]:
        requests_total.labels(endpoint="runs").inc()
        rows = platform.store.runs(task_id=task_id)[-limit:]
        return [r.model_dump(mode="json") | {"duration_s": r.duration_s} for r in rows]

    @app.get("/api/incidents", dependencies=[viewer])
    def incidents(calibration_days: int = Query(default=14, ge=1, le=60)) -> list[dict[str, Any]]:
        requests_total.labels(endpoint="incidents").inc()
        loaded = load_platform_series(platform.store, platform.settings.data_dir)
        if not loaded:
            return []
        engine, model = platform.detector(loaded, calibration_days)
        scored = engine.score(loaded)
        graph = observed_lineage(platform.store.runs(), CONSUMERS)
        out = []
        _, grouped = build_incidents(engine.alerts(scored), graph, PRIMARY_GROUPING)
        for incident in grouped:
            out.append(
                {
                    "incident_id": incident.incident_id,
                    "start": incident.start.isoformat(),
                    "end": incident.end.isoformat(),
                    "entities": sorted(incident.entities),
                    "alerts": [a.model_dump(mode="json") for a in incident.alerts[:50]],
                    "hypotheses": [h.__dict__ for h in rank_root_causes(incident, graph, "evidence")[:3]],
                    "model": model,
                }
            )
        return out


def _register_models(app: FastAPI, platform: Platform, viewer: Any, admin: Any) -> None:
    @app.get("/api/models", dependencies=[viewer])
    def models() -> dict[str, Any]:
        registry = platform.registry
        return {
            "versions": [
                {
                    "version": v.version,
                    "stage": v.stage.value,
                    "created_at": v.created_at,
                    "fingerprint": v.fingerprint,
                    "run_id": v.run_id,
                    "detectors": v.state["detectors"],
                    "incidents_per_day": v.state["incidents_per_day"],
                    "multiplier": v.state["multiplier"],
                }
                for v in registry.versions(DETECTOR_MODEL)
            ],
            "history": registry.history(DETECTOR_MODEL),
        }

    @app.get("/api/models/drift", dependencies=[viewer])
    def drift(recent_days: int = Query(default=7, ge=1, le=60)) -> dict[str, Any]:
        champion = platform.registry.champion(DETECTOR_MODEL)
        if champion is None:
            raise HTTPException(404, "no champion model has been promoted")
        loaded = load_platform_series(platform.store, platform.settings.data_dir)
        if not loaded:
            raise HTTPException(404, "no metrics recorded yet")
        report = drift_report(AlertEngine.from_state(champion.state), loaded, recent_days=recent_days)
        return {"model_version": champion.version, **report}

    @app.post("/api/models/{version}/promote")
    def promote(version: int, body: Promotion, caller: Caller = admin) -> dict[str, Any]:
        try:
            promoted = platform.registry.promote(
                DETECTOR_MODEL,
                version,
                actor=caller.identity,
                reason=body.reason,
                evidence={"reference": body.evidence},
            )
        except (KeyError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"version": promoted.version, "stage": promoted.stage.value}


def _register_recovery(
    app: FastAPI, platform: Platform, telemetry: Telemetry, viewer: Any, operator: Any, admin: Any
) -> None:
    requests_total = telemetry.counter("api_requests_total", "API requests", ("endpoint",))

    @app.get("/api/recovery/operations", dependencies=[viewer])
    def operations() -> list[dict[str, Any]]:
        return [
            {
                "name": o.name,
                "default_level": int(o.default_level),
                "description": o.description,
                "params": o.params.model_json_schema(),
            }
            for o in OPERATIONS.values()
        ]

    @app.post("/api/recovery/plans", dependencies=[operator])
    def submit(plan: RecoveryPlan) -> dict[str, Any]:
        requests_total.labels(endpoint="submit").inc()
        try:
            sub = platform.recovery().submit(plan)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {
            "plan_id": plan.plan_id,
            "status": sub.status.value,
            "level": None if sub.level is None else int(sub.level),
            "reasons": sub.reasons,
        }

    @app.post("/api/recovery/plans/{plan_id}/approve")
    def approve(plan_id: str, body: Approval, caller: Caller = operator) -> dict[str, Any]:
        try:
            sub = platform.recovery().approve(plan_id, f"{body.approver} ({caller.identity})")
        except (KeyError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"plan_id": plan_id, "status": sub.status.value}

    @app.post("/api/recovery/plans/{plan_id}/execute", dependencies=[operator])
    def execute(plan_id: str) -> dict[str, Any]:
        try:
            result = platform.recovery().execute(plan_id)
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        return {
            "plan_id": plan_id,
            "status": result.status.value,
            "error": result.error,
            "checks": [c.detail for c in result.checks],
        }

    @app.post("/api/recovery/emergency-stop", dependencies=[admin])
    def emergency_stop() -> dict[str, str]:
        platform.recovery().emergency_stop("api-admin")
        return {"status": "stopped"}

    @app.get("/api/audit", dependencies=[viewer])
    def audit(plan_id: str | None = None) -> list[dict[str, Any]]:
        return [e | {"ts": e["ts"].isoformat()} for e in platform.store.audit_entries(plan_id)]


def app_from_env() -> FastAPI:  # pragma: no cover - uvicorn entry point
    return create_app(Settings())
