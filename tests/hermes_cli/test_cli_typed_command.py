"""``/plan``, ``/learn`` and ``/init`` send a prompt the user never typed. The command as it was typed
goes to the agent beside it, and the model's text stays the prompt.

These drive the real ``HermesCLI`` input loop; only the agent is scripted.
"""

import copy
from unittest.mock import MagicMock, patch

import pytest

from agent.plan_prompt import build_plan_prompt
from hermes_cli.cli_loops_mixin import AutomaticPrompt
from tests.hermes_cli.test_cli_leftover_steer_delivery import _cli_with, _turn_patches


def _run(typed):
    """Submit ``typed`` and everything it queues; returns the turns as ``(text, typed_text)``."""
    cli, agent = _cli_with([("done", None)] * 2)
    cli._app = MagicMock()
    turns = []
    run = agent.run_conversation
    agent.run_conversation = lambda **kw: turns.append((kw["user_message"], agent._typed_text_pending)) or run(**kw)
    p_creds, p_route, p_init = _turn_patches(cli)
    with p_creds, p_route, p_init, patch.object(cli, "_tui_after_turn"):
        cli._pending_input.put(typed)
        while not cli._pending_input.empty():
            cli._tui_process_one_input(cli._pending_input.get_nowait())
    return turns


@pytest.mark.parametrize(("typed", "task"), [
    ("/plan", ""), ("/plan a trip", "a trip"), ("/plan two\nlines", "two\nlines"),
])
def test_the_command_goes_beside_the_prompt_it_stands_for(typed, task):
    assert _run(typed) == [(build_plan_prompt(task), typed)]


@pytest.mark.parametrize("typed", ["/learn how we deploy", "/init", "/init mention the tests"])
def test_learn_and_init_do_the_same(typed):
    ((text, sent),) = _run(typed)
    assert sent == typed and text != typed and type(text) is str


def test_what_the_user_typed_as_it_is_has_nothing_beside_it():
    assert _run("just a message") == [("just a message", "")]
    assert _run(build_plan_prompt("a trip")) == [(build_plan_prompt("a trip"), "")]


def test_a_pasted_text_is_put_back_in_the_command_too(tmp_path):
    (tmp_path / "paste.txt").write_text("a long\ntrip", encoding="utf-8")
    ref = f"[Pasted text #1: 2 lines \u2192 {tmp_path / 'paste.txt'}]"
    assert _run(f"/plan {ref}") == [(build_plan_prompt("a long\ntrip"), "/plan a long\ntrip")]


def test_a_queued_prompt_keeps_its_command_when_copied():
    twin = copy.deepcopy(AutomaticPrompt("the prompt", typed="/plan"))
    assert (twin, twin.typed) == ("the prompt", "/plan")
