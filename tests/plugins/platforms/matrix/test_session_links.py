"""``@session:PROFILE/ID`` in outbound text becomes a link to the session's thread, only in the sent event."""

import asyncio
import re
from html import unescape

import pytest

from gateway.config import PlatformConfig
from persistence.conversation.sessions import NewSession
from persistence_assembly import open_persistence, profile_scope
from plugins.platforms.matrix import session_links
from plugins.platforms.matrix.adapter import MatrixAdapter

ME, READER, OTHER = "@bot:bots.example", "@reader:home.example", "@other:home.example"
ROOM, SHARED = "!room:bots.example", "!shared:bots.example"
SID, THREAD = "20261201_120000_abc123", "$thread-root_1"
REF = f"@session:default/{SID}"
URL = "https://matrix.to/#/%21room%3Abots.example/%24thread-root_1?via=bots.example"
LINK = f"[The title]({URL})"


class _Client:
    def __init__(self):
        self.sent, self.asked, self.state_store = [], [], self

    async def send_message_event(self, _room, _kind, content):
        self.sent.append(content)
        return "$sent"

    async def get_members(self, _room):
        return [ME, READER]  # cached, so it can lack people

    async def get_joined_members(self, room):
        self.asked.append(room)
        return dict.fromkeys({ROOM: [ME, READER], SHARED: [ME, READER, OTHER]}.get(room, []))


@pytest.fixture
def adapter():
    adapter = MatrixAdapter(PlatformConfig(enabled=True, token="t", extra={
        "homeserver": "https://matrix.bots.example", "user_id": ME}))
    adapter._client = _Client()
    with open_persistence(profile_scope()) as store:  # held open as the gateway does
        adapter.store = store
        yield adapter


def _add(adapter, session_id=SID, title="The title", source="matrix", chat_id=ROOM, thread_id=THREAD, **fields):
    adapter.store.sessions.create(NewSession(
        session_id=session_id, source=source, chat_id=chat_id, thread_id=thread_id, **fields))
    adapter.store.sessions.set_title(session_id, title)


def _send(adapter, text, room=ROOM):
    assert asyncio.run(adapter.send(room, text)).success
    assert "m.mentions" not in adapter._client.sent[-1]
    return adapter._client.sent[-1]


def _links(content):
    return [(href, unescape(label)) for href, label in re.findall(
        r'<a href="([^"]*)">(.*?)</a>', content.get("formatted_body", ""))]


@pytest.mark.parametrize("text", ["See {}.", "**{}**", "_{}_", "__{}__", "Done!{}", "`x` {} [`y`](https://e.com)"])
def test_reference_becomes_a_link_to_the_thread(adapter, text):
    _add(adapter)
    for ref in (REF, f"@session:{SID}"):
        content = _send(adapter, text.format(ref))
        assert content["body"].replace("\u200b", "") == text.format(LINK)
        assert (URL, "The title") in _links(content)


@pytest.mark.parametrize("text", [
    f"`{REF}`", f"```\n{REF}\n\n{REF}\n```", f"- a:\n  ~~~\n  {REF}\n\n  ~~~", f"Run: ```sh\n\n{REF}\n```",
    f"Being written:\n```\n{REF}", f"[about {REF}](https://e.com)", f"[x](https://e.com/{REF})", f"[x]({REF})"])
def test_code_and_links_are_left_alone(adapter, text):
    _add(adapter)
    assert _send(adapter, text)["body"] == text


@pytest.mark.parametrize("title", [
    f"[WIP] `foo` *b* _c_ <script> 🧵 {OTHER} @room [again \\", "a | b", "$$ a $$", "`` a"])
def test_title_cannot_break_the_link(adapter, title):
    _add(adapter, title=title)
    for text in (f"Costs $5 or $$ {REF} in $ and $$ `y`", f"| a | b |\n|---|---|\n| {REF} | `y` |"):
        content = _send(adapter, text)
        [(href, label)] = _links(content)
        assert href == URL
        assert label.replace("\u200b", "") == title
        assert "<code>y</code>" in content["formatted_body"]


def test_session_without_a_thread_shows_its_title(adapter):
    _add(adapter, title="# 1 thing", thread_id=None)
    assert _send(adapter, REF) == {"msgtype": "m.text", "body": "\u200b# 1 thing"}


def test_only_people_who_could_see_a_session_see_its_title(adapter):
    _add(adapter, "terminal", "Terminal", source="cli", chat_id=None, thread_id=None)
    _add(adapter, "elsewhere", "Another room's", chat_id=SHARED)
    _add(adapter, "chat", "Another platform's", source="discord")
    _add(adapter, "subagent", "Subagent's", source="subagent", chat_id=None, thread_id=None)
    _add(adapter, "theirs", "Another profile's", profile_name="work")
    _add(adapter, "relabelled", "Relabelled", source="subagent", chat_id=None, thread_id=None)
    adapter.store.routing.record_session_peer("relabelled", source="local", session_key="k")
    assert adapter.store.sessions.get("relabelled").source == "local"
    assert _send(adapter, "@session:terminal @session:default/terminal")["body"] == "\u200bTerminal \u200bTerminal"
    for text in ("@session:elsewhere @session:chat @session:subagent @session:theirs @session:relabelled",
                 "@session:unknown @session:work/terminal"):
        assert _send(adapter, text)["body"] == text
    for room in (SHARED, "!unknown:bots.example"):
        assert _send(adapter, "@session:terminal", room)["body"] == "@session:terminal"
    assert adapter._client.asked == [ROOM, SHARED, "!unknown:bots.example"]  # once a message, if it needs to


def test_streamed_reply_never_shows_a_broken_link(adapter):
    _add(adapter)
    text = f"See _{REF}_. Done"
    for end in range(1, len(text) + 1):
        assert asyncio.run(adapter.edit_message(ROOM, "$sent", text[:end])).success
        content = adapter._client.sent[-1]
        assert _links(content) == _links(content["m.new_content"])
        assert _links(content) in ([], [(URL, "The title")]), text[:end]
        assert "m.mentions" not in content
    assert content["m.new_content"]["body"] == f"See _{LINK}_. Done"


def test_long_message_is_split_by_its_length_with_links(adapter):
    adapter.max_message_length = 1000
    _add(adapter)
    _send(adapter, "\n".join(f"{i}. word {REF} word" for i in range(40)))
    sent = adapter._client.sent
    assert len(sent) > 1
    assert all(len(content["body"].encode()) <= 1000 for content in sent)
    assert [link for content in sent for link in _links(content)] == [(URL, "The title")] * 40


@pytest.mark.parametrize("failure", ["broken", "slow"])
def test_failed_lookup_still_sends_the_message(adapter, failure, monkeypatch):
    _add(adapter)
    _add(adapter, "terminal", "Terminal", source="cli", chat_id=None, thread_id=None)
    timeout = asyncio.timeout
    monkeypatch.setattr(session_links.asyncio, "timeout", lambda seconds: timeout(seconds / 100))

    async def lookup(_room):
        if failure == "broken":
            raise OSError("database is locked")
        await asyncio.Event().wait()

    monkeypatch.setattr(adapter._client, "get_joined_members", lookup)
    assert _send(adapter, f"{REF} @session:terminal")["body"] == f"{REF} @session:terminal"
