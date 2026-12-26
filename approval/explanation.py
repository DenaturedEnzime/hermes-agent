"""Lets a plugin explain a request in its prompt, through the ``approval_explanation`` hook."""

import contextvars
import logging
import threading
import time
from functools import partial

from approval import context as _ctx
from approval.human_wait import activity_heartbeat, human_wait_window
from tools.context import get_interrupt_reason, is_interrupted

logger = logging.getLogger("approval.gate")

# Seconds a plugin can hold a prompt back for
TIMEOUT = 60


def explain(session_key: str, payload: dict) -> tuple[str, str | None]:
    """The explanation, and why the turn ended if it did meanwhile."""
    try:
        from approval.gate import _gateway_notify_cb
        from hermes_cli.lifecycle import has_hook, invoke_hook
        if not has_hook("approval_explanation"):
            return "", None
        answers: list = []

        def ask() -> None:
            answers.extend(invoke_hook(
                "approval_explanation", **payload, tool_call_id=_ctx._approval_tool_call_id.get()))

        worker = threading.Thread(target=contextvars.copy_context().run, args=(ask,), daemon=True)
        notify_cb = _gateway_notify_cb(session_key)
        deadline = time.monotonic() + TIMEOUT
        heartbeat = activity_heartbeat("having an approval explained")
        worker.start()
        with human_wait_window(session_key):
            while True:
                finished = not worker.is_alive()
                if is_interrupted():
                    return "", get_interrupt_reason() or "turn interrupted"
                if _gateway_notify_cb(session_key) != notify_cb:
                    return "", "the turn ended before the prompt was shown"
                if finished:
                    return next((answer for answer in answers if isinstance(answer, str) and answer), ""), None
                if time.monotonic() >= deadline:
                    logger.warning("Explaining an approval took too long")
                    return "**No explanation this time**, it took too long.", None
                worker.join(0.1)
                heartbeat()
    except Exception:
        logger.warning("Couldn't have an approval explained", exc_info=True)
        return "", None


def with_explanation(adapter, chat_id: str, prompt: str, explanation: str | None) -> str:
    """The prompt with the explanation last, so it can't be taken for the parts Hermes wrote. If it
    doesn't fit in the same message it loses bullets, but not the notes below them."""
    if not explanation:
        return prompt
    try:
        from gateway.platforms.base_exec_approval import messages_needed
        messages = partial(messages_needed, adapter, chat_id)

        lines, shortened = explanation.split("\n"), False
        while messages(text := prompt + "\n\n" + "\n".join(lines)) > messages(prompt):
            bullets = [n for n, line in enumerate(lines) if line.startswith("- ")]
            if len(bullets) <= shortened:
                text = prompt + "\n\n**No explanation this time**, there's no room for it."
                return text if messages(text) <= messages(prompt) + ("````" not in prompt) else prompt
            lines[bullets[-1 - shortened]:bullets[-1] + 1] = ["- … (shortened to fit)"]
            shortened = True
        return text
    except Exception:
        logger.warning("Couldn't add an explanation to an approval", exc_info=True)
        return prompt
