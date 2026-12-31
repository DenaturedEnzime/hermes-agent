"""The phone app gets a named link for ``@session`` references; other clients and the database don't."""

import asyncio
import copy
import json
import threading
import time
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from markdown_it import MarkdownIt

from hermes_cli import dashboard_auth
from hermes_constants import get_hermes_home
from persistence.conversation.messages import NewMessage
from persistence.conversation.sessions import NewSession
from persistence_assembly import open_persistence, profile_scope
from tui_gateway import app_session_links, server
from tui_gateway import ws as ws_mod

from tests.hermes_cli.conftest_dashboard_auth import StubAuthProvider

REF = "@session:default/20261201_120000_abc123"
TITLE = "🚀 Deploy machines"
URL = "matrix:roomid/room:bots.example/e/thread%2Froot%2B1?via=agents.enzim.ee"
LINKED = f"[{TITLE}]({URL}) ({REF})"
APP = "Hermes%20Agent/55 CFNetwork/3896.300.71.2.4 Darwin/27.3.0"
BROWSER = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/27.0 Mobile/15E148 Safari/604.1"
DESKTOP = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Hermes/1.1.1 Chrome/146.0.0.0 Electron/44.12.1 Safari/537.36"
THREAD = {"source": "matrix", "chat_id": "!room:bots.example", "thread_id": "$thread/root+1"}


@pytest.fixture(autouse=True)
def store():
    with open_persistence(profile_scope()) as store:
        for name, fields in {"20261201_120000_abc123": {}, "main-chat": {"thread_id": None}, "discord": {"source": "discord"},
                             "of-another-profile": {"profile_name": "work"}, "reader": {"source": "cli"}}.items():
            store.sessions.create(NewSession(session_id=name, **{**THREAD, **fields}))
        store.sessions.set_title("20261201_120000_abc123", TITLE)
        yield store


@pytest.fixture
def titled(monkeypatch):
    """Gives every session a title as it is, since older rows can hold what ``set_title`` cleans up now."""
    def use(title):
        lookups, session = [], SimpleNamespace(profile_name=None, title=title, **THREAD)
        store = SimpleNamespace(sessions=SimpleNamespace(get=lambda name: lookups.append(name) or session))
        monkeypatch.setattr(app_session_links, "open_persistence", lambda _scope: nullcontext(store))
        return lookups
    return use


def _linked(text):
    return app_session_links._with_links({"role": "assistant", "text": text}, profile_scope())["text"]


def _sent_back(text):
    return app_session_links.without_added_links({"text": text})["text"]


def _links(tokens):
    """Each link's target and text in parsed Markdown."""
    for token in tokens:
        children = token.children or []
        for index, child in enumerate(children):
            if child.type == "link_open":
                inside = children[index + 1:next(i for i in range(index, len(children)) if children[i].type == "link_close")]
                assert {part.type for part in inside} <= {"text", "text_special"}
                yield child.attrs["href"], "".join(part.content for part in inside).replace("\u200b", "")


@pytest.mark.parametrize("text", [
    "See {}.", "**{}**", "({})", "{}, {} and @session:main-chat", "- [ ] `x` {}\n\n```\ny\n```\n{}",
    "| a | b |\n|---|---|\n| {} | {} |", "see ([a](b) and {}", "[a](b){}", "[x]{}"])
def test_each_reference_to_a_thread_gets_one_link(text):
    linked = text.replace("{}", LINKED)
    assert _linked(text.replace("{}", REF)) == linked
    markdown = MarkdownIt("commonmark").enable("table")
    assert [link for link in _links(markdown.parse(linked)) if link[0] != "b"] == [(URL, TITLE)] * text.count("{}")
    assert _sent_back(linked) == text.replace("{}", REF)


@pytest.mark.parametrize("similar", [LINKED[:-1], f"[x](https://e.com) ({REF})", f"[x](matrix:u/someone) ({REF})"])
def test_a_client_can_send_something_similar(similar):
    assert _sent_back(f"a {similar} b") == f"a {similar} b"


@pytest.mark.parametrize("text", [
    f"Done!{REF}", f"`{REF}`", f"```\n{REF}\n```", f"~~~\n{REF}", f"[about {REF}](https://e.com)", rf"[\[a\] {REF}](https://e.com)",
    f"[[a] {REF}](https://e.com)", f"[x]({REF})", f"https://e.com/{REF}", "@session:main-chat @session:discord",
    "@session:unknown @session:work/20261201_120000_abc123 @session:of-another-profile"])
def test_everything_else_is_left_alone(text):
    assert _linked(text) == text


@pytest.mark.parametrize("hostile", [
    "[", "[a", "[\\", "[\\\\", "[\\]", "[x](", "[[a]", "``a", "`\n\n", "```~~~", "[a](matrix:roomid/", "[a](matrix:roomid/b) ",
    "[a](matrix:roomid/b) (@session:c", REF])
def test_hostile_text_does_not_hold_up_the_gateway(hostile):
    text = REF + hostile * (100_000 // len(hostile))
    start = time.process_time()
    _linked(text)
    _sent_back(text)
    assert time.process_time() - start < 2  # brackets took over 4 s


def _sent(kind, *frames):
    async def run():
        sent = []

        async def send_text(line):
            sent.append(json.loads(line))
        transport = ws_mod.WSTransport(SimpleNamespace(send_text=send_text), asyncio.get_running_loop())
        transport.client_identity = {"name": "app", "kind": kind}
        await transport.write_many_async(list(frames))
        return sent
    return asyncio.run(run())


def _event(kind, **payload):
    return {"method": "event", "params": {"type": kind, "payload": payload}}


def _history(text):
    return {"id": 1, "result": {"messages": [{"role": "user", "text": REF},
                                             {"role": "assistant", "text": text, "display_content": text, "display_commentary": [text]}]}}


def test_only_the_phone_app_gets_links_over_the_socket():
    frames = [_event("message.delta", text=REF), _event("message.interim", text=REF),
              _event("message.complete", text=REF, content=REF), _history(REF)]
    assert _sent("desktop", *frames) == _sent("webapp", *frames) == frames
    assert _sent("mobile", *frames) == [
        frames[0], _event("message.interim", text=LINKED),
        _event("message.complete", text=LINKED, content=LINKED, response_transformed=True), _history(LINKED)]


@pytest.mark.parametrize("problem", ["failed", "slow"])
def test_a_failed_or_slow_lookup_is_tried_once_per_batch_and_changes_nothing(monkeypatch, problem):
    lookups, given_up = [], threading.Event()

    def lookup(scope):
        lookups.append(scope)
        if problem == "failed":
            raise OSError("database is locked")
        given_up.wait(5)
        return open_persistence(scope)
    monkeypatch.setattr(app_session_links, "_TIMEOUT_S", 0.2)
    monkeypatch.setattr(app_session_links, "open_persistence", lookup)
    monkeypatch.setattr(app_session_links.logger, "warning", lambda *_args, **_options: given_up.set())
    frames = [_history(REF)] * 3
    assert _sent("mobile", *frames) == frames and len(lookups) == 1
    given_up.clear()
    assert asyncio.run(app_session_links.link_history(frames[0], get_hermes_home(), asyncio.to_thread)) is frames[0]


def test_a_session_is_looked_up_once_per_load_and_the_original_is_kept(titled):
    lookups = titled(TITLE)
    payload = {"messages": [{"role": "assistant", "content": REF + " " + REF.replace("default/", "")}] * 50}
    before = copy.deepcopy(payload)
    linked = asyncio.run(app_session_links.link_history(payload, get_hermes_home(), asyncio.to_thread))
    assert linked["messages"][-1]["content"].count(f"[{TITLE}]") == 2
    assert payload == before and len(lookups) == 1


@pytest.fixture
def signed_in(monkeypatch):
    """A client that signed in and holds the cookie, as the app and a browser do."""
    from hermes_cli.web_server import app
    for name, value in {"bound_host": "hermes.example", "bound_port": 443, "auth_required": True}.items():
        monkeypatch.setattr(app.state, name, value, raising=False)
    dashboard_auth.clear_providers()
    dashboard_auth.register_provider(StubAuthProvider())
    client = TestClient(app, base_url="https://hermes.example")
    client.get("/auth/login?provider=stub")
    yield client
    dashboard_auth.clear_providers()


@pytest.mark.parametrize("agent, profile, links", [
    (APP, "", 1), (APP, "work", 1), (APP.replace("%20", " "), "", 1), (APP.replace("%20Agent/55", "/54"), "", 1),
    (BROWSER, "", 0), (DESKTOP, "", 0)])
def test_each_message_route_links_for_the_phone_app_only(signed_in, agent, profile, links):
    ref, with_link = (text.replace("default", profile or "default") for text in (REF, LINKED))
    home = get_hermes_home() / "profiles" / profile if profile else get_hermes_home()
    home.mkdir(parents=True, exist_ok=True)
    with open_persistence(profile_scope(home=home)) as own:
        if profile:
            own.sessions.create(NewSession(session_id="20261201_120000_abc123", **THREAD))
            own.sessions.set_title("20261201_120000_abc123", TITLE)
            own.sessions.create(NewSession(session_id="reader", source="cli"))
        for role in ("user", "assistant"):
            own.messages.append("reader", NewMessage(role=role, content=ref + " and more" * 200))
    url, query = "/api/sessions/reader/messages", {"profile": profile} if profile else {}
    prompt, reply = (row["id"] for row in signed_in.get(url, params=query).json()["messages"])
    token = next(cookie.value for cookie in signed_in.cookies.jar if cookie.name.endswith("hermes_session_at"))
    # The app may hold a copy without links; Desktop can also sign in with a token
    extra = {"If-None-Match": signed_in.get(url, params=query).headers["etag"]} if links else {"Authorization": f"Bearer {token}"}
    for path, prompts in ((url, 1), (f"{url}/around", 1), (f"{url}/{reply}", 0)):
        got = signed_in.get(path, params={**query, "row_id": prompt}, headers={"User-Agent": agent, **extra})
        assert (got.status_code, got.text.count(with_link), got.text.count("matrix:"), got.text.count(ref)) == (200, links, links, prompts + 1)


def _dispatched(monkeypatch, *lines):
    """The requests that ``handle_ws`` passes on for a client's frames."""
    inbound, dispatched = iter(lines), []

    class Socket:
        async def accept(self): pass
        async def close(self): pass
        async def send_text(self, _line): pass

        async def receive_text(self):
            try:
                return next(inbound)
            except StopIteration:
                raise ws_mod._WebSocketDisconnect() from None
    monkeypatch.setattr(server, "_WS_ORPHAN_REAP_GRACE_S", 0)
    monkeypatch.setattr(server, "dispatch", lambda request, _transport: dispatched.append(request["params"]))
    asyncio.run(ws_mod.handle_ws(Socket()))
    return dispatched


@pytest.mark.parametrize("title, shown", [(title, title) for title in [
    "👩‍👩‍👧 [WIP] a ]b[ [", "a\\", "\\] \\\\[", "`x` ``", "a | b", "$1 <b>x</b>", "@session:default/x @me", "*a* _b_ ~~c~~", "](https://e.com) x"]] + [
    (" a\n\n b\t", "a b"), (None, "Sable")])
def test_any_title_makes_a_link_that_is_gone_again_when_a_client_sends_it_back(monkeypatch, titled, title, shown):
    titled(title)
    linked = _linked(REF)
    markdown = MarkdownIt("commonmark").enable(["strikethrough", "table"])
    assert list(_links(markdown.parse(linked))) == list(_links(markdown.parse(f"| h |\n|---|\n| {linked} |"))) == [(URL, shown)]

    typed = ' and ([Sable](matrix:roomid/x/e/y)) "\\" [x](https://e.com) (@session:x) ([y](matrix:roomid/x/e/y))'
    request = {"id": 1, "method": "prompt.submit", "params": {
        "text": f'([a](b) "{linked}"{typed}', "quotes": [{"text": f"{linked} {linked}"}], "answer": [linked, 1]}}
    assert _dispatched(monkeypatch, json.dumps(request)) == [
        {"text": f'([a](b) "{REF}"{typed}', "quotes": [{"text": f"{REF} {REF}"}], "answer": [REF, 1]}]
