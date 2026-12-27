"""The classic CLI names itself on every connection it dials, before anything else, so that plugins can
tell its turns from another client's."""
import asyncio
import json
import threading

import pytest
from websockets.asyncio.server import serve

from hermes_cli.gateway_connection import GatewayConnection


class Owner:
    """A gateway on a real socket that records what each connection sends."""

    def __init__(self, refuses_label):
        self.refuses_label = refuses_label
        self.lives = []
        self.port = None
        self._up = threading.Event()
        self._thread = threading.Thread(target=lambda: asyncio.run(self._main()), name="label-test-gateway")

    async def _peer(self, ws):
        life = []
        self.lives.append(life)
        async for raw in ws:
            request = json.loads(raw)
            life.append((request["method"], request["params"]))
            if request["method"] == "client.capabilities" and self.refuses_label:
                answer = {"error": {"code": 4001, "message": "invalid_params"}}
            else:
                answer = {"result": {}}
            await ws.send(json.dumps({"jsonrpc": "2.0", "id": request["id"], **answer}))
            if request["method"] == "hang.up":
                return

    async def _main(self):
        self._loop, self._stop = asyncio.get_running_loop(), asyncio.Event()
        async with serve(self._peer, "127.0.0.1", 0) as server:
            self.port = next(iter(server.sockets)).getsockname()[1]
            self._up.set()
            await self._stop.wait()

    def __enter__(self):
        self._thread.start()
        assert self._up.wait(10)
        return self

    def __exit__(self, *_exc):
        self._loop.call_soon_threadsafe(self._stop.set)
        self._thread.join(10)


@pytest.mark.parametrize("refuses_label", [False, True], ids=["current", "older"])
def test_every_connection_starts_with_the_label_and_works_without_it(monkeypatch, refuses_label):
    label = ("client.capabilities", {"client": {"name": "hermes-cli", "kind": "tui"}})
    with Owner(refuses_label) as owner:
        monkeypatch.setenv("HERMES_TUI_GATEWAY_URL", f"ws://127.0.0.1:{owner.port}/api/ws")
        connection = GatewayConnection()
        try:
            connection.call("ping")
            connection.call("hang.up")
            connection._thread.join(10)
            connection.call("ping")
        finally:
            connection.close()
    assert owner.lives == [[label, ("ping", {}), ("hang.up", {})], [label, ("ping", {})]]
