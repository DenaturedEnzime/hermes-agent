"""Links to the Matrix thread for ``@session`` references in the phone app, which shows the references as plain text.

``@session:ID`` becomes ``[session's name](matrix:...) (@session:ID)`` in the assistant's text in what the app is sent.
That's undone in what clients send over the WebSocket, so the database only holds the reference. Delete this once the
app supports ``@session`` links.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import re
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional
from urllib.parse import quote

from persistence import ProfileScope
from persistence_assembly import open_persistence, profile_scope

logger = logging.getLogger(__name__)

# The app reloads a chat over HTTP after each reply. CFNetwork is Apple's HTTP library: Desktop (Electron) and browsers
# send "Mozilla/5.0 ..." without it. Build 55 calls itself "Hermes%20Agent", build 54 "Hermes"
APP_USER_AGENT_RE = re.compile(r"Hermes(?:(?:%20| )Agent)?/\S+ CFNetwork/")

_TIMEOUT_S = 2.0
# Any name counts, as the session may have been renamed. Without the lookbehind, many "\[" would take seconds
_ADDED_RE = re.compile(
    r"(?<!\\)\[(?:\\.|[^\\\[\]\n])++\]\(matrix:roomid/[^()\s]*\) \((@session:[\w.:/-]++)\)", re.ASCII)
# Code and links come first, so that references in them are passed over. The limits keep hostile text from taking seconds.
# Straight after a "!", the added link would be an image
_REFERENCE_RE = re.compile(
    r"(?P<fence>`{3,}+|~{3,}+)[\s\S]*?(?:(?P=fence)|\Z)|``[^\n]{1,2000}?``|`(?:[^`\n]|\n(?!\n)){1,2000}`"
    r"|\[(?:\\.|[^\[\]\\\n]|\[[^\[\]\n]{0,300}\]){1,300}+\]\([^)\n]{1,2000}+\)"
    r"|(?<![A-Za-z0-9/\\!])(?P<ref>@session:(?:(?P<profile>[\w-]+)/)?(?P<id>[\w.:-]*[^\W_]))", re.ASCII)


def _label(title: Optional[str]) -> str:
    """*title* as a link's text, escaped as in the Matrix adapter's ``session_links``."""
    label = re.sub(r"[\\`*_~|\[\]]", r"\\\g<0>", " ".join((title or "").split()))
    return re.sub(r"[@<$]", "\\g<0>\u200b", label) or "Sable"  # neither a mention, a tag nor math


def _with_links(value: Any, scope: ProfileScope) -> Any:
    """A copy of *value* with a link for each reference in the assistant's text to a session with a Matrix thread."""
    with open_persistence(scope) as store:
        get_session = functools.cache(lambda session_id: store.sessions.get(session_id))

        def link(match: re.Match) -> str:
            if match["id"] is None or match["profile"] not in (None, scope.name):
                return match[0]
            session = get_session(match["id"])
            if (session is None or session.source != "matrix" or session.profile_name not in (None, scope.name)
                    or not session.chat_id or not session.thread_id):
                return match[0]
            room, event = (quote(name[1:], safe=":") for name in (session.chat_id, session.thread_id))
            return f"[{_label(session.title)}](matrix:roomid/{room}/e/{event}?via=agents.enzim.ee) ({match['ref']})"

        def linked(text: Any) -> Any:
            if isinstance(text, list):
                return [linked(part) for part in text]
            return _REFERENCE_RE.sub(link, text) if isinstance(text, str) and "@session:" in text else text

        def walk(item: Any) -> Any:
            if isinstance(item, list):
                return [walk(child) for child in item]
            if not isinstance(item, dict):
                return item
            item = {key: walk(child) for key, child in item.items()}
            payload = item.get("payload")
            if item.get("role") == "assistant":
                for key in item.keys() & {"text", "content", "display_content", "display_commentary"}:
                    item[key] = linked(item[key])
            elif item.get("type") in ("message.complete", "message.interim") and isinstance(payload, dict):
                for key in payload.keys() & {"text", "content"}:  # content is a second copy of the text
                    text = linked(payload[key])
                    if text != payload[key] and item["type"] == "message.complete":
                        payload["response_transformed"] = True  # differs from what streamed, so it replaces that
                    payload[key] = text
            return item

        return walk(value)


def _mentions_session(value: Any) -> bool:
    if isinstance(value, (dict, list)):
        return any(map(_mentions_session, value.values() if isinstance(value, dict) else value))
    return isinstance(value, str) and "@session:" in value


async def _attempt(convert: Callable[[], Any], run: Callable[..., Awaitable[Any]] = asyncio.to_thread) -> Any:
    try:
        return await asyncio.wait_for(run(convert), _TIMEOUT_S)
    except Exception:
        logger.warning("couldn't add session links for the phone app", exc_info=True)
        return None


async def link_frame(line: str) -> Optional[str]:
    """A serialized WebSocket frame with links, or None if that failed or took too long."""
    return await _attempt(lambda: json.dumps(_with_links(json.loads(line), profile_scope()), ensure_ascii=False))


async def link_history(payload: dict, home: Path, run: Callable[..., Awaitable[Any]]) -> dict:
    """An HTTP message route's reply with links, or as it was if that failed or took too long. *run* is the route's
    own thread pool."""
    if not _mentions_session(payload):
        return payload
    return await _attempt(lambda: _with_links(payload, profile_scope(home=home)), run) or payload


def without_added_links(item: dict) -> dict:
    """An object in a client's frame with the bare references again, such as in a quoted reply."""
    def bare(value: Any) -> Any:
        return _ADDED_RE.sub(r"\1", value) if isinstance(value, str) else value
    # clarify.lock takes a list as the answer to a question with several choices
    return {key: [bare(part) for part in value] if isinstance(value, list) else bare(value) for key, value in item.items()}
