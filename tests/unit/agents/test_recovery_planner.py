"""LLM recovery planner: it can only pick from the verified menu, and anything else escalates."""

from __future__ import annotations

import pytest

from datasentinel.agents.llm import LLMError
from datasentinel.agents.recovery_planner import choose_recovery, describe
from datasentinel.recovery.plan import PlanStep, RecoveryPlan
from tests.unit.agents.test_diagnosis import Scripted, bundle


def plan(op: str, rationale: str) -> RecoveryPlan:
    return RecoveryPlan(
        plan_id=f"p-{op}",
        incident_id="inc",
        proposed_by="llm-planner",
        rationale=rationale,
        steps=(PlanStep(op=op, params={}),),
    )


OPTIONS = {"escalate": plan("escalate", "hand over"), "monitor:silver_orders": plan("none", "resumes")}


def test_valid_choice_returns_that_menu_plan() -> None:
    client = Scripted([{"choice": "monitor:silver_orders", "evidence_ids": ["A1"], "reasoning": "crash"}])
    choice = choose_recovery(bundle(), OPTIONS, client)
    assert (choice.option, choice.valid) == ("monitor:silver_orders", True)
    assert choice.plan is OPTIONS["monitor:silver_orders"]
    assert "RECOVERY OPTIONS" in client.prompts[0]
    assert "<<<UNTRUSTED" in client.prompts[0]  # log text stays fenced


@pytest.mark.parametrize(
    ("reply", "problem"),
    [
        ({"choice": "drop_table", "evidence_ids": ["A1"], "reasoning": ""}, "unknown option"),
        ({"choice": "monitor:silver_orders", "evidence_ids": ["Z9"], "reasoning": ""}, "unknown evidence"),
        ({"choice": "monitor:silver_orders", "evidence_ids": [], "reasoning": ""}, "missing"),
    ],
)
def test_invalid_answers_escalate(reply: dict[str, object], problem: str) -> None:
    choice = choose_recovery(bundle(), OPTIONS, Scripted([reply]))
    assert (choice.option, choice.valid) == ("escalate", False)
    assert problem in choice.problems[0]


def test_llm_failure_escalates_and_menu_must_offer_escalation() -> None:
    class Broken(Scripted):
        def complete_json(self, *args: object, **kwargs: object) -> dict[str, object]:
            raise LLMError("server down")

    choice = choose_recovery(bundle(), OPTIONS, Broken([]))
    assert choice.option == "escalate"
    assert choice.error is not None
    with pytest.raises(ValueError, match="escalate"):
        choose_recovery(bundle(), {"monitor:x": OPTIONS["monitor:silver_orders"]}, Scripted([]))
    assert describe("escalate", OPTIONS["escalate"]).startswith("- escalate: hand over")
