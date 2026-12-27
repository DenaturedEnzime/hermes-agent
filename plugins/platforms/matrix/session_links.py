"""``@session:PROFILE/ID`` in outbound text, as a link to the session's Matrix thread.

Hermes's own apps open the reference itself, so the stored reply keeps it and only the event that's sent differs.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import re
from typing import Any, Callable, Optional
from urllib.parse import quote

from persistence_assembly import open_persistence

logger = logging.getLogger(__name__)

_LOCAL_SOURCES = {"cli", "tui", "gui", "desktop", "local"}
_REFERENCE_RE = re.compile(r"(?<![A-Za-z0-9/\\])@session:(?:([\w-]+)/)?([\w.:-]*[^\W_])", re.ASCII)


async def link_sessions(adapter: Any, room_id: str, text: str) -> str:
    """*text* with its references linked, or unchanged if that fails: a message matters more than its links."""
    if "@session:" not in text:
        return text
    try:
        protected, regions = adapter._protect_outbound_mention_regions(text)
        references = {match[0]: match.groups() for match in _REFERENCE_RE.finditer(protected)}
        # Asked at most once, and of the server: after a restart the cached list can lack most of a quiet room
        members = functools.cache(lambda: asyncio.ensure_future(adapter._client.get_joined_members(room_id)))
        async with asyncio.timeout(5):
            found = {ref: await _markdown(adapter, room_id, members, *parts) for ref, parts in references.items()}

        def _restore(part: str) -> str:  # a link's region can hold a code span's
            return re.sub("\x00MENTION_PROTECTED(\\d+)\x00", lambda match: _restore(regions[int(match[1])]), part)

        linked = _REFERENCE_RE.sub(lambda match: found[match[0]] or match[0], protected)
        return _restore(linked.replace("![", "!\u200b["))  # "Done!@session:ID" isn't an image
    except Exception:
        logger.warning("Matrix: couldn't look up session links", exc_info=True)
        return text


async def _markdown(
    adapter: Any, room_id: str, members: Callable[[], asyncio.Future], profile: Optional[str], session_id: str,
) -> Optional[str]:
    """A link to the session's thread, its title if it has none, or None if the room may not know of it."""
    scope = adapter._profile_scope
    if profile not in (None, scope.name):
        return None
    with open_persistence(scope) as store:
        session = await store.aio.sessions.get(session_id)
    if session is None or session.profile_name not in (None, scope.name):
        return None
    here = session.source == "matrix" and session.chat_id == room_id
    # A subagent's or another chat's session can become a local one, but keeps where it was created
    local = {session.source, session.created_source or session.source} <= _LOCAL_SOURCES
    if not here and not (local and len(await members()) == 2):
        return None
    label = re.sub(r"[\\`*_|\[\]]", r"\\\g<0>", " ".join((session.title or "").split()))
    label = re.sub(r"[@<$]", "\\g<0>\u200b", label)  # neither a mention, a tag nor math
    if not here or not session.thread_id:
        return label and f"\u200b{label}"  # nor a heading or list
    server = adapter._user_id.partition(":")[2]  # ours is in every room we're in
    return (f"[{label or session_id[:8] + '…'}](https://matrix.to/#/{quote(room_id, safe='')}/"
            f"{quote(session.thread_id, safe='')}?via={quote(server, safe='')})")
