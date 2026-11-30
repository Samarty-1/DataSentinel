from __future__ import annotations

from datetime import UTC, datetime, timedelta

from datasentinel.cli.main import main
from datasentinel.simulation.campaign import CampaignSpec
from datasentinel.simulation.enterprise import Enterprise, EnterpriseConfig
from datasentinel.simulation.scenarios import plan_campaign
from datasentinel.simulation.stress import SCENARIOS

BASE = EnterpriseConfig(start=datetime(2026, 1, 5, tzinfo=UTC))


def test_baseline_changes_nothing() -> None:
    assert SCENARIOS["baseline"].enterprise_config(BASE) == BASE


def test_scenarios_change_only_what_they_name() -> None:
    low = SCENARIOS["low_traffic"].enterprise_config(BASE)
    assert low.base_orders_per_hour == 30.0
    assert low.late_fraction == BASE.late_fraction
    late = SCENARIOS["noisy_lateness"].enterprise_config(BASE)
    assert (late.late_fraction, late.late_delay_hours) == (0.15, (2.0, 10.0))


def test_sales_peaks_raise_expected_traffic_inside_a_peak_only() -> None:
    config = SCENARIOS["sales_peaks"].enterprise_config(BASE)
    peak = config.peaks[0]
    peaked, plain = Enterprise(config), Enterprise(BASE)
    inside = peak.start + timedelta(hours=1)
    assert peaked.expected_orders(inside) == plain.expected_orders(inside) * peak.multiplier
    before = peak.start - timedelta(hours=3)
    assert peaked.expected_orders(before) == plain.expected_orders(before)


def test_campaign_spec_defaults_match_the_planner() -> None:
    spec = CampaignSpec("x", 1)
    plan = plan_campaign("x", 1, BASE.start, duration_hours=spec.duration_hours, gap_hours=spec.gap_hours)
    assert plan.faults == plan_campaign("x", 1, BASE.start).faults


def test_fault_timing_scenarios_reach_the_plan() -> None:
    short = SCENARIOS["short_faults"]
    assert short.duration_hours is not None
    plan = plan_campaign("x", 1, BASE.start, incidents=10, duration_hours=short.duration_hours)
    assert all(f.end - f.start <= timedelta(hours=2) for f in plan.faults)


def test_unknown_scenario_is_rejected(tmp_path) -> None:  # type: ignore[no-untyped-def]
    args = ["campaign", "--name", "x", "--seed", "1", "--data-dir", str(tmp_path / "d"),
            "--truth", str(tmp_path / "t.db"), "--scenario", "no_such_scenario"]  # fmt: skip
    assert main(args) == 2
