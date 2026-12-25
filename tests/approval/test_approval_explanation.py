"""Waiting for a plugin's explanation keeps what 1.1.3 promises about a prompt whose asker stopped waiting."""

import threading

import pytest

from approval import explanation, gate
from approval.gateway_wait import _await_gateway_decision


@pytest.mark.parametrize("over_while", ["explaining", "waiting"])
def test_a_prompt_nobody_waits_for_anymore_takes_no_answer(monkeypatch, over_while):
    over, asked = threading.Event(), []

    def explain(session_key, payload):
        if over_while == "explaining":
            over.set()
        return "why", None

    def notify(data):
        asked.append(data["explanation"])
        over.set()
        assert gate.resolve_gateway_approval("s", "once") == 0

    monkeypatch.setattr(explanation, "explain", explain)
    decision = _await_gateway_decision(
        "s", notify, {"command": "c", "description": "d", "pattern_key": "k"}, coalesce=False, ended=over.is_set)
    assert decision["choice"] is None and not decision["resolved"]
    assert asked == ([] if over_while == "explaining" else ["why"])
    assert not gate.list_gateway_approvals("s")
