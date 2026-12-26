"""Matrix shows code exactly as it was written, whatever the rest of its formatting changes."""
from __future__ import annotations

import re

import pytest

from gateway.config import PlatformConfig
from plugins.platforms.matrix.adapter import MatrixAdapter

FENCE = "`" * 3


def _adapter():
    return MatrixAdapter(PlatformConfig(enabled=True, token="x", extra={"homeserver": "https://m.example", "user_id": "@bot:m.example"}))


@pytest.mark.parametrize("text", [
    "a `once=1 <script>x</script>` b", "a \\``once=1 <script>x</script>` b", "a ``once=1 ` ![b](c)`` d", "set once=1 there", f"````\n{FENCE}\n once=1 ![b](c) @a:m.example\n{FENCE}\n````"])
def test_other_messages_keep_their_code_too(text):
    adapter = _adapter()
    event = adapter._build_text_message_content(adapter.format_message(text))
    html = event.get("formatted_body", text)
    code = "".join(re.findall("<code.*?</code>", html, re.DOTALL))
    assert "once=1" in html and ("&lt;script&gt;x&lt;/script&gt;" in code) is ("<script>" in text)
    assert ("![b](c)" in code) is ("![b](c)" in text) and "m.mentions" not in event


def test_code_in_a_link_comes_back():
    html = _adapter()._build_text_message_content("[`x`](https://a.example) @b:m.example")["formatted_body"]
    assert "<code>x</code>" in html and "MENTION" not in html


def test_unsafe_html_outside_code_is_still_removed():
    adapter = _adapter()
    html = adapter._markdown_to_html('<b onclick="x">a</b> <a href="javascript:x">b</a> <script>c</script> <b\nonclick=x title=">" onx=1>d</b>')
    assert not re.search("<[^>]*(onclick|javascript|script)", html)


def test_the_counter_of_a_split_message_doesnt_break_its_code():
    chunks = _adapter().truncate_message(f"{FENCE}sh\n" + "**x**\n" * 100 + FENCE, 200)
    assert len(chunks) > 2 and not any("<strong>" in _adapter()._markdown_to_html(chunk) for chunk in chunks)
