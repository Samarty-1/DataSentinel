"""The hourly observer logs an opening proposal without running its steps."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from datasentinel.contracts import Alert, Severity
from datasentinel.core.config import Settings
from datasentinel.simulation.enterprise import EnterpriseConfig
from datasentinel.simulation.online_recovery import PLAN_LOG, OnlineRecovery
from datasentinel.simulation.runner import Simulation
from tests.conftest import T0


def test_opening_proposal_uses_current_hour_and_is_not_executed(tmp_path: Path) -> None:
    sim = Simulation(Settings(data_dir=tmp_path), EnterpriseConfig(seed=42, base_orders_per_hour=12))
    opened = T0 + timedelta(hours=1)
    observer = OnlineRecovery(sim, opened, declare_peaks=True)
    failure = Alert(
        alert_id="initial",
        ts=opened,
        entity="task:gold_daily_revenue",
        metric="failed",
        value=1.0,
        expected=0.0,
        score=30.0,
        detector="test",
        severity=Severity.CRITICAL,
        message="gold refresh failed",
    )
    followup = failure.model_copy(
        update={
            "alert_id": "followup",
            "ts": opened + timedelta(hours=1),
            "entity": "gold.daily_revenue",
            "metric": "rows_written",
            "score": 6.0,
        }
    )
    try:
        result = sim.step()
        before = sim.store.runs()
        with (
            patch.object(observer.engine, "alerts", return_value=[failure]),
            patch.object(observer.engine, "score", wraps=observer.engine.score) as score,
        ):
            observer.observe(result)
        assert max(s.index[-1].to_pydatetime() for s in score.call_args.args[0]) == opened
        assert sim.store.runs() == before
        row = json.loads((tmp_path / PLAN_LOG).read_text(encoding="utf-8"))
        assert row["proposed_at"] == opened.isoformat()
        assert [step["op"] for step in row["plan"]["steps"]] == ["rerun_tasks"]

        result = sim.step()
        with patch.object(observer.engine, "alerts", return_value=[failure, followup]):
            observer.observe(result)
        assert len((tmp_path / PLAN_LOG).read_text(encoding="utf-8").splitlines()) == 1
    finally:
        sim.close()


def test_off_by_default_uses_original_campaign_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from datasentinel.cli import main as cli  # noqa: PLC0415
    from datasentinel.simulation import campaign  # noqa: PLC0415

    seen = []

    def run(spec, settings, truth_path, config, **kwargs):  # type: ignore[no-untyped-def]
        seen.append(spec.online_recovery)
        return campaign.CampaignPlan(spec.name, (), set())

    monkeypatch.setattr(campaign, "run_campaign", run)
    flags = [
        "campaign",
        "--name",
        "test",
        "--seed",
        "12",
        "--data-dir",
        str(tmp_path / "ops"),
        "--truth",
        str(tmp_path / "truth.db"),
    ]
    assert cli.main(flags) == 0
    assert cli.main([*flags, "--online-recovery"]) == 0
    assert seen == [False, True]
