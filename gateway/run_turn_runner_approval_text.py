"""Plain-text ``/approve`` prompt for adapters whose ``send`` cuts long text instead of splitting it.

ntfy, Photon, LINE and plugin adapters such as DingTalk (``splits_long_messages = False``) deliver
only the first N characters of a message. The default prompt puts the command first, so on those
surfaces a long command pushed the answer instructions and the deadline past the cut. Here the
instructions come first, and a command that would still be cut is shown shortened with the prompt
marked Deny-only (a command that fits only beside Deny is shown whole, with a notice saying why only
Deny is offered): the same rule and notice the button cards use (``render_exec_approval``).
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable

from agent.i18n import t
from gateway.platforms.base_exec_approval import approval_kind_of, ea_t, is_schedule_kind

_SPARE = "." * 100  # room for "No explanation this time" below the prompt, so that it never breaks a fence


def kind_and_body(approval_data: dict, command: str, description: str) -> tuple[str, str]:
    """``(kind, body)`` of the prompt: a schedule prompt's body is the job description; the
    ``command`` it carries is a synthetic ``<cronjob_manage> ...`` label nobody needs to read."""
    kind = approval_kind_of(approval_data)
    return kind, (description if is_schedule_kind(kind) else command)


def approval_text_prompt(adapter: Any, chat_id: str, session_key: str, request_id: str | None, command: str,
                         description: str, prefix: str, why: str = "", audience: str = "", deny_only: bool = False,
                         **flags: bool) -> str:
    """The plain-text approval prompt for ``adapter``. An adapter that splits long messages gets the
    default layout; one whose send cuts text gets ``_cutting_text_prompt``, and when even that cannot
    show the whole command the request is marked Deny-only like a card that could not. The optional
    ``why`` line rides as the reason's tail only on a prompt that offers every choice; otherwise it is
    left out before the command is shortened or a choice dropped. ``deny_only`` is for a prompt that couldn't be sent."""
    from approval.gate import restrict_gateway_approval_text_to_deny
    from gateway.platforms.base_exec_approval import with_why
    if deny_only:
        restrict_gateway_approval_text_to_deny(session_key, request_id)
        return _cutting_text_prompt(adapter, chat_id, command, _short_reason(adapter, description), prefix,
                                    audience=audience, shorten=True, **flags)[0]
    for reason in ((with_why(description, why), description) if why else (description,)):
        text, deny_only = _text_prompt(adapter, chat_id, command, reason, prefix, audience=audience, **flags)
        if not deny_only:
            return text
    restrict_gateway_approval_text_to_deny(session_key, request_id)  # once, for the prompt actually sent
    return text


async def send_text_prompt(adapter: Any, chat_id: str, text: str, deny_only: Callable[[], str], metadata: dict) -> Any:
    """Send the prompt. If the adapter finds that it wouldn't arrive as written, which measuring can't always
    foresee, it sends nothing, and the text of ``deny_only`` goes out instead."""
    checked = {**metadata, "_approvable": True} if getattr(adapter, "_EA_HOLDS_LONG_FENCES", False) else metadata
    result = await adapter.send(chat_id, text, metadata=checked)
    if checked is not metadata and getattr(result, "error_kind", None) == "bad_format":
        result = await adapter.send(chat_id, await asyncio.to_thread(deny_only), metadata=metadata)
    return result


def _short_reason(adapter: Any, reason: str) -> str:
    """The reason beside a command that's cut, cut like it, as only one message can hold a longer fence."""
    from gateway.platforms.base import BasePlatformAdapter
    from gateway.platforms.base_exec_approval import as_code
    return as_code(BasePlatformAdapter._truncate_preview(reason, 500)) if getattr(
        adapter, "_EA_HOLDS_LONG_FENCES", False) else reason


def _fits_one_message(adapter: Any, chat_id: str, text: str) -> bool:
    from gateway.platforms.base_exec_approval import messages_needed
    # Without the spare room too: it can turn one message that's too big for its formatting into two that aren't
    return all(messages_needed(adapter, chat_id, each) == 1 for each in (text, text + _SPARE))


def _text_prompt(adapter: Any, chat_id: str, command: str, description: str, prefix: str,
                 audience: str = "", **flags: bool) -> tuple[str, bool]:
    """``(prompt, deny_only)`` without registering anything."""
    from gateway.platforms.base_exec_approval import as_code, send_cannot_prove_whole
    from gateway.run import _format_exec_approval_fallback
    reason = as_code(description) if getattr(adapter, "_EA_HOLDS_LONG_FENCES", False) else description
    if getattr(adapter, "splits_long_messages", True):
        text = _format_exec_approval_fallback(command, reason, prefix, audience=audience, **flags)
        # A capped split drops the instructions too, and any split breaks a fence of more than three backticks
        if not any(send_cannot_prove_whole(adapter, chat_id, each) for each in (text, text + _SPARE)) and (
                "````" not in text or _fits_one_message(adapter, chat_id, text)):
            return text, False
    return _cutting_text_prompt(adapter, chat_id, command, _short_reason(adapter, description), prefix,
                                audience=audience, **flags)


def _cutting_text_prompt(adapter: Any, chat_id: str, command: str, description: str, prefix: str, *,
                         allow_permanent: bool = True, allow_session: bool = True,
                         smart_denied: bool = False, audience: str = "", shorten: bool = False) -> tuple[str, bool]:
    """``(prompt, deny_only)``: instructions and deadline ahead of the command, so a cut can only
    shorten the command; when the whole prompt does not fit, or to ``shorten`` it anyway, a shortened command
    and Deny alone.
    LINE has no ``MAX_MESSAGE_LENGTH``, so its 4096 default is used: conservative, never cut."""
    from gateway.platforms.base import fit_prefix
    from gateway.platforms.base_exec_approval import (
        approval_kind, approval_timeout_seconds, code_fence, ea_header_text, fit_fenced, ea_reason_label_text,
        format_approval_deadline_line)
    limit = adapter.max_message_length_for_chat(chat_id)
    measure = adapter.message_len_fn_for_chat(chat_id)
    heading = t("gateway.exec_approval.smart_deny_heading") if smart_denied else f"⚠️ **{ea_header_text()}**"

    def fits(text: str) -> bool:
        return measure(text) <= limit and (
            not getattr(adapter, "splits_long_messages", True) and "````" not in text
            or _fits_one_message(adapter, chat_id, text))

    def prompt(choices: list[str], notice: str, shown: str, fence: str) -> str:
        instructions = (t("gateway.exec_approval.text_choice_joiner").join(choices[:-1])
                        + t("gateway.exec_approval.text_choice_last", choice=choices[-1])) if choices[1:] else f"{choices[0]}.\n"
        deadline = format_approval_deadline_line(approval_timeout_seconds())
        who = f"\n{audience}" if audience else ""
        if schedule:  # the body is the model-written job description: fenced like a command, nothing "flagged"
            return f"{heading}\n\n{instructions}{notice}{deadline}{who}\n{fence}\n{shown}\n{fence}"
        return (f"{heading}\n\n{instructions}{notice}{deadline}{who}"
                f"\n\n{ea_reason_label_text()}: {description}\n{fence}\n{shown}\n{fence}")

    schedule = is_schedule_kind()
    choices = [ea_t("gateway.exec_approval.text_choice_once", prefix=prefix)]
    if not smart_denied and allow_session:
        choices.append(ea_t("gateway.exec_approval.text_choice_session", prefix=prefix))
        if allow_permanent:
            choices.append(ea_t("gateway.exec_approval.text_choice_always", prefix=prefix))
    choices.append(t("gateway.exec_approval.text_choice_deny", prefix=prefix))
    full = prompt(choices, "", command, code_fence(command))
    if not shorten and fits(full):
        return full, False
    deny = [t("gateway.exec_approval.text_choice_deny", prefix=prefix)]
    # The whole command fits beside Deny alone but not beside every choice: say so, not "shortened".
    whole = prompt(deny, t("gateway.exec_approval.text_prompt_deny_only") + "\n", command, code_fence(command))
    if not shorten and fits(whole):
        return whole, True
    notice = ea_t("gateway.exec_approval.truncated_deny_only", total=len(command)) + "\n"
    # The fence is sized from the shortened command, so it always closes within the cut; the budget stays
    # under the whole command so the "shortened" notice is never shown beside the full text.
    shown, fence = fit_fenced(command, lambda fence: fit_prefix(command, max(0, min(
        measure(command) - 1, getattr(adapter, "_EA_CMD_BUDGET", limit),
        limit - measure(prompt(deny, notice, "", fence)) - measure("..."))), measure))
    return prompt(deny, notice, shown, fence), True
