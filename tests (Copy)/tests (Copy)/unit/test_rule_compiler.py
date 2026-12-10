"""English-to-AST compiler fixtures (RC-001 … RC-020) and Night 0 ASTs."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from nightwatch.rulelang import compile_rule

CASES_PATH = Path(__file__).resolve().parents[1] / "cases" / "rule_compilation_cases.json"
CASES = json.loads(CASES_PATH.read_text(encoding="utf-8"))["cases"]


def ast(rule):
    compiled = compile_rule(rule)
    return {
        "when": compiled["when"],
        "then": compiled["then"],
        "stop": compiled["stop"],
    }


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_rule_compilation_fixture(case):
    assert ast(case["rule"]) == case["expected"]


def test_compiled_rule_carries_id_and_priority():
    rule = {"id": "R-X", "priority": 7, "enabled": True, "text": "If the amount is 1 or more, approve it with no fraud reason, and keep checking the rest."}
    compiled = compile_rule(rule)
    assert compiled["id"] == "R-X"
    assert compiled["priority"] == 7
    assert compiled["enabled"] is True


def test_disabled_rule_is_marked_disabled():
    rule = {"id": "R-X", "priority": 7, "enabled": False, "text": "If the amount is 1 or more, approve it with no fraud reason, and keep checking the rest."}
    assert compile_rule(rule)["enabled"] is False


def test_freezing_decline_rule():
    rule = {
        "id": "R-Z",
        "priority": 1,
        "enabled": True,
        "text": "If the amount is 50000 or more, decline it as an account takeover, freeze the account, and don't check any further rules.",
    }
    compiled = compile_rule(rule)
    assert compiled["then"] == {
        "decision": "DECLINE",
        "reason": "ACCOUNT_TAKEOVER",
        "freeze": True,
    }
    assert compiled["stop"] is True
