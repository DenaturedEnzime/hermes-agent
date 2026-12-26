"""An approval prompt's command goes through the module-level ``_redact_approval_command`` seam.

Credential fixtures are built at runtime from a benign prefix + a run of
``X`` characters (the same trick tests/agent/test_redact.py uses): they match
the redactor regexes so the assertions stay meaningful, but contain no real
or real-looking key, so secret scanners do not flag this file.
"""

import asyncio
from types import SimpleNamespace

from gateway.run import _redact_approval_command

# Synthetic, scanner-safe credential fixture. It matches its redactor regex
# but is unmistakably fake -- a run of X's, never a real or real-format key.
_FAKE_GHP = "ghp_" + "X" * 36


class TestRedactApprovalCommand:
    """Contract for the approval-prompt seam used by the gateway."""

    def test_shows_what_looks_like_a_secret(self):
        raw = "curl -H 'Authorization: token " + _FAKE_GHP + "' https://api.github.com"
        assert _redact_approval_command(raw) == raw


class TestApprovalCommandWiring:
    """The chat-platform approval notify (TurnRunner._approval_notify_sync) must send the whole
    command on both the card and the text fallback, without mutating the approval payload."""

    def test_chat_platform_path_sends_the_whole_command(self):
        import asyncio
        from types import SimpleNamespace
        from gateway.run_turn_runner import TurnRunner

        async def exercise():
            for card_success in (True, False):
                sent = []

                class Adapter:
                    def pause_typing_for_chat(self, chat_id):
                        pass

                    async def send_exec_approval(self, **kwargs):
                        sent.append(kwargs['command'])
                        return SimpleNamespace(success=card_success, error=None)

                    async def send(self, chat_id, text, **kwargs):
                        sent.append(text)
                        return SimpleNamespace(success=True)

                ctx = SimpleNamespace(_status_adapter=Adapter(), _status_chat_id='fixture',
                    _status_thread_metadata=None, session_key='redaction-fixture',
                    _loop_for_step=asyncio.get_running_loop(), stream_consumer_holder=[None])
                turn = TurnRunner(SimpleNamespace(), ctx)
                raw = 'curl -H "Authorization: token ' + _FAKE_GHP + '" https://example.test'
                approval = {'command': raw, 'description': 'fixture'}
                await asyncio.to_thread(turn._approval_notify_sync, approval)
                assert len(sent) == (1 if card_success else 2)
                assert all(raw in text for text in sent)
                assert approval['command'] == raw

        asyncio.run(exercise())


class TestApprovalTextFallbackContract:
    def test_smart_deny_only_advertises_one_operation(self):
        from gateway.run import _format_exec_approval_fallback

        text = _format_exec_approval_fallback(
            "rm -rf /", "dangerous deletion", "/",
            allow_permanent=False, smart_denied=True,
        )
        assert "`/approve`" in text
        assert "approve session" not in text
        assert "approve always" not in text

    def test_text_fallback_says_silence_means_no(self, monkeypatch):
        """Surfaces without buttons get the same deadline line as the button card."""
        from gateway.run import _format_exec_approval_fallback

        monkeypatch.setattr("gateway.platforms.base_exec_approval.approval_timeout_seconds", lambda: 300)
        text = _format_exec_approval_fallback("rm -rf /", "recursive delete", "/")
        assert "recursive delete" in text
        assert "5 minutes" in text
        for step in ("`/approve`", "`/approve session`", "`/approve always`", "`/deny`"):
            assert step in text


def test_copies_of_a_prompt_use_its_masked_command(monkeypatch):
    """Masking the shown one again would miss parts that only the ``.env`` it came from gives away."""
    from approval import gate
    from gateway import run_turn_runner_approval_settle as settle, session_prompt_hooks as hooks
    from gateway.platforms.api_server_run_idempotency import _encode_status

    data = {"request_id": "r1", "command": "SMTP_PASSWORD=abcd efgh ijkl", "masked_command": "SMTP_PASSWORD=***",
            "file_diff": {"path": "/f", "diff": "@@ -0,0 +1 @@\n+SMTP_PASSWORD=abcd efgh ijkl"}}
    copies = [_encode_status({"approval": data})]

    monkeypatch.setattr(hooks, "_enqueue", lambda _hook, _authority, payload: copies.append(str(payload)))
    table = hooks.PromptTable()
    table["r1"] = ("route", {"kind": "approval", "command": data["command"], "file_diff": data["file_diff"]})
    hooks.control_opened(None, "s", SimpleNamespace(pending=table), "r1", data["masked_command"])

    async def edit(_chat, _message, text, **_):
        copies.append(text)
        return SimpleNamespace(success=True)

    monkeypatch.setattr(gate, "register_gateway_settle", lambda _key, _id, notice: notice("timeout"))
    context = SimpleNamespace(session_key="k", _status_chat_id="c", _status_thread_metadata=None, _status_adapter=SimpleNamespace(
        edit_message=edit, max_message_length_for_chat=lambda _: 4096, message_len_fn_for_chat=lambda _: len))
    settle.register_timeout_notice(
        SimpleNamespace(_ctx=context, _schedule=lambda sending, _: asyncio.run(sending)), data, command=data["command"], card_message_id="m1")
    assert len(copies) == 3 and not any("ijkl" in copy for copy in copies)
