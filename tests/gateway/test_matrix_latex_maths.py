"""Outbound ``$$...$$`` becomes Element ``data-mx-maths`` markup (#106458), and no other dollars do."""

import asyncio
from html.parser import HTMLParser

import pytest

from gateway.config import PlatformConfig
from gateway.run import _format_exec_approval_fallback
from plugins.platforms.matrix.adapter import MatrixAdapter

ONE_LINE = 'tern capture $(jq -r .block $D/agent.json) --window "$(jq -r .window $D/agent.json)"'
MULTI_LINE = """\
for f in "$SRC"/*.txt; do
  cp "$f" "$DST/$(basename "$f")" && echo "$f:$?"
done
echo $$ > /tmp/pid; kill -0 $$ && awk '{print $1, $2}' <<< "$$ $x"
"""


def _adapter() -> MatrixAdapter:
    return MatrixAdapter(PlatformConfig(
        enabled=True, token="syt_test_token",
        extra={"homeserver": "https://matrix.example.org", "user_id": "@bot:example.org"}))


class _Reader(HTMLParser):
    """The text a client shows, and the part of it in code."""

    def __init__(self, html):
        super().__init__()
        self.text, self.code, self._depth = "", [], 0
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag == "code":
            self._depth += 1
            self.code.append("")

    def handle_endtag(self, tag):
        self._depth -= tag == "code"

    def handle_data(self, data):
        self.text += data
        if self._depth:
            self.code[-1] += data


def _approval_prompt(command, max_length=None):
    """What a client shows of the approval prompt for *command*, one entry per message."""
    sent = []

    class _Client:
        async def send_message_event(self, _room, _kind, content):
            sent.append(content["formatted_body"])
            return "$event"

    adapter = _adapter()
    adapter._client = _Client()
    if max_length:
        adapter.max_message_length = max_length
    prompt = _format_exec_approval_fallback(command, "a reason", "/")
    assert asyncio.run(adapter.send("!room:example.org", prompt)).success
    assert not any("data-mx-maths" in html for html in sent)
    return [_Reader(html) for html in sent]


def test_display_math_survives_sanitizer_with_escaped_tex():
    content = _adapter()._build_text_message_content("Wave: $$a<b$$ and $$ \\hat{H}\\Psi = E\\Psi $$")
    html = content["formatted_body"]
    assert '<div data-mx-maths="a&lt;b">a&lt;b</div>' in html
    assert '<div data-mx-maths="\\hat{H}\\Psi = E\\Psi">\\hat{H}\\Psi = E\\Psi</div>' in html
    assert "$" not in html
    # Plain-text fallback keeps the raw TeX for clients without the Labs feature.
    assert content["body"] == "Wave: $$a<b$$ and $$ \\hat{H}\\Psi = E\\Psi $$"


@pytest.mark.parametrize("text", [
    "costs $5 to $10",
    "either $5, $10 or 20$, whichever",
    "$HOME and $PATH",
    "it's in $HOME/$(id -u), or $(pwd) if unset",
    "HERMESTEX7HERMESTEXEND is not ours",
])
def test_dollars_in_ordinary_text_are_not_math(text):
    html = _adapter()._markdown_to_html(text)
    assert _Reader(html).text == text
    assert "data-mx-maths" not in html


@pytest.mark.parametrize("command", [ONE_LINE, MULTI_LINE, "echo $$ | tee a.$$ b.$$"])
def test_approval_prompt_shows_the_exact_command(command):
    (message,) = _approval_prompt(command)
    assert command.strip("\n") in [code.strip("\n") for code in message.code]


def test_approval_prompt_split_over_messages_shows_the_whole_command():
    command = "\n".join(f'echo "$A{i}" "$(cat $D/{i})" $$ {i} $$' for i in range(60))
    messages = _approval_prompt(command, max_length=700)
    assert len(messages) > 2
    shown = [line for message in messages for code in message.code for line in code.splitlines()]
    assert [line for line in shown if line.startswith("echo")] == command.splitlines()


@pytest.mark.parametrize("text, code", [
    ("run `echo $$` then `kill $$` and `wait $$`", ["echo $$", "kill $$", "wait $$"]),
    ("`$A and $(b)`, or `$$ x $$`", ["$A and $(b)", "$$ x $$"]),
    ("~~~sh\necho $$ <b> $$\n~~~", ["echo $$ <b> $$\n"]),
    ("indented:\n\n    echo $$ & kill $$", ["echo $$ & kill $$\n"]),
])
def test_code_is_never_math(text, code):
    html = _adapter()._markdown_to_html(text)
    assert _Reader(html).code == code
    assert "data-mx-maths" not in html


def test_math_after_code_still_renders():
    html = _adapter()._markdown_to_html("`$$ a $$` is $$a^2$$")
    assert _Reader(html).code == ["$$ a $$"]
    assert '<div data-mx-maths="a^2">a^2</div>' in html
