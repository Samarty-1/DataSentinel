"""Control-plane API: roles, rate limiting, reads and the recovery lifecycle over real data.

Requests go through httpx's ASGI transport (no network, no extra test-client dependency).
"""

from __future__ import annotations

import asyncio
import json
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from datasentinel.api.app import create_app
from datasentinel.api.security import KeyRing
from datasentinel.cli.main import main
from datasentinel.core.config import Settings
from datasentinel.simulation.enterprise import EnterpriseConfig
from datasentinel.simulation.runner import Simulation
from tests.conftest import T0

KEYS = {"viewer": "v-key", "operator": "o-key", "admin": "a-key"}


class Client:
    def __init__(self, app: FastAPI) -> None:
        self.app = app

    def request(self, method: str, url: str, role: str | None = None, **kwargs: Any) -> httpx.Response:
        headers = {"X-API-Key": KEYS[role]} if role else {}

        async def call() -> httpx.Response:
            transport = httpx.ASGITransport(app=self.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                return await client.request(method, url, headers=headers, **kwargs)

        return asyncio.run(call())

    def get(self, url: str, role: str | None = None, **kwargs: Any) -> httpx.Response:
        return self.request("GET", url, role, **kwargs)

    def post(self, url: str, role: str | None = None, **kwargs: Any) -> httpx.Response:
        return self.request("POST", url, role, **kwargs)


@pytest.fixture(scope="module")
def data_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("api")
    config = EnterpriseConfig(seed=4, start=T0, customers=100, products=20, base_orders_per_hour=30)
    sim = Simulation(Settings(data_dir=root), config)
    sim.run(4)
    sim.close()
    return root


def make(data_dir: Path, keys: str, per_minute: int = 600) -> FastAPI:
    return create_app(Settings(data_dir=data_dir), keys=KeyRing.from_env(keys), per_minute=per_minute)


@pytest.fixture
def client(data_dir: Path) -> Iterator[Client]:
    app = make(data_dir, ",".join(f"{role}:{key}" for role, key in KEYS.items()))
    yield Client(app)
    app.state.platform.close()


def test_unauthenticated_and_unknown_keys_are_refused(client: Client) -> None:
    assert client.get("/api/health").status_code == 401
    assert client.get("/api/version").status_code == 200  # public


def test_roles_gate_writes(client: Client) -> None:
    plan = {
        "plan_id": "p1",
        "incident_id": "i",
        "proposed_by": "t",
        "rationale": "",
        "steps": [{"op": "none", "params": {}}],
    }
    assert client.post("/api/recovery/plans", "viewer", json=plan).status_code == 403
    response = client.post("/api/recovery/plans", "operator", json=plan)
    assert response.status_code == 200
    assert response.json()["status"] == "approved"
    assert client.post("/api/recovery/emergency-stop", "operator").status_code == 403


def test_reads_return_real_platform_state(client: Client) -> None:
    health = client.get("/api/health", "viewer").json()
    assert "bronze.orders_raw" in {h["entity"] for h in health}
    signal = next(s for h in health for s in h["signals"] if s["metric"] == "dlq_rate")
    assert signal["measured"] == 0.0
    lineage = client.get("/api/lineage", "viewer").json()
    edge = {"source": "silver.orders", "target": "task:gold_daily_revenue", "provenance": "observed"}
    assert edge in lineage["edges"]
    assert len(client.get("/api/runs", "viewer", params={"task_id": "silver_orders"}).json()) == 4
    series = client.get(
        "/api/series", "viewer", params={"entity": "silver.orders", "metric": "rows_valid"}
    ).json()
    assert len(series) == 4


def test_unsafe_plan_is_rejected_through_the_api(client: Client) -> None:
    plan = {
        "plan_id": "p2",
        "incident_id": "i",
        "proposed_by": "agent",
        "rationale": "",
        "steps": [{"op": "rollback_table", "params": {"table": "bronze.orders_raw", "snapshot_id": 1}}],
    }
    assert client.post("/api/recovery/plans", "operator", json=plan).json()["status"] == "rejected"
    assert client.post("/api/recovery/plans/p2/execute", "operator").status_code == 403
    audit = client.get("/api/audit", "viewer", params={"plan_id": "p2"}).json()
    assert [e["action"] for e in audit] == ["proposed", "rejected"]


def test_rate_limit(data_dir: Path) -> None:
    app = make(data_dir, "viewer:v-key", per_minute=3)
    limited = Client(app)
    codes = [limited.get("/api/recovery/operations", "viewer").status_code for _ in range(5)]
    app.state.platform.close()
    assert codes[:3] == [200, 200, 200]
    assert 429 in codes[3:]


def test_bad_key_configuration_fails_fast() -> None:
    with pytest.raises(ValueError, match="role:key"):
        KeyRing.from_env("superuser:x")


def test_model_registry_via_cli_and_api(
    data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    copy = tmp_path / "platform"
    shutil.copytree(data_dir, copy)
    base = ["--data-dir", str(copy)]
    assert main(["model", "fit", *base, "--calibration-days", "0", "--detectors", "robust_z"]) == 0
    fitted = json.loads(capsys.readouterr().out)
    assert (fitted["version"], fitted["stage"]) == (1, "candidate")
    app = make(copy, ",".join(f"{role}:{key}" for role, key in KEYS.items()))
    client = Client(app)
    try:
        listing = client.get("/api/models", "viewer").json()
        assert [v["stage"] for v in listing["versions"]] == ["candidate"]
        assert listing["versions"][0]["detectors"] == ["robust_z"]
        body = {"reason": "baseline model", "evidence": fitted["run_id"]}
        assert client.post("/api/models/1/promote", "operator", json=body).status_code == 403
        promoted = client.post("/api/models/1/promote", "admin", json=body)
        assert promoted.json() == {"version": 1, "stage": "champion"}
        assert client.post("/api/models/1/promote", "admin", json=body).status_code == 409
        history = client.get("/api/models", "viewer").json()["history"]
        assert history[-1]["stage"] == "champion"
        assert history[-1]["actor"] != "system"
        engine, model = app.state.platform.detector([], 14)
        assert model["source"] == "registry"
        assert engine.detectors == ["robust_z"]
    finally:
        app.state.platform.close()
    assert main(["model", "list", *base]) == 0
    assert json.loads(capsys.readouterr().out)["versions"][0]["stage"] == "champion"
