"""MCP session recovery after a server restart (wave 42, question 117).

A streamable HTTP server that restarts forgets its sessions and answers the old
``Mcp-Session-Id`` with 404 Not Found. SPARK then opens one new session for that
server and retries, but only when the server cannot have run the call: a tool is
never run twice. The stub server (:mod:`tests.mcp_stub_server`) records every
``echo`` it ran and every session it opened, so the tests count both.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator
from typing import Any

import httpx2
import pytest

from spark import mode
from spark.identity import audit
from spark.mcp_integration import client as client_module
from spark.mcp_integration.client import MCPClient, MCPServerConfig
from spark.mcp_integration.manager import MCPManager, MCPToolRefused
from spark.mode import DatabaseSettings, Dialect, Mode, RuntimeSettings
from tests.mcp_stub_server import StubServer, _stop, serving

LOGGER = "spark.mcp_integration.client"
REOPENED = "lost its session; opening a new one"


@pytest.fixture
def stub() -> Iterator[StubServer]:
    with serving() as server:
        yield server


@pytest.fixture
def server_mode() -> Iterator[None]:
    mode.configure(RuntimeSettings(Mode.SERVER, DatabaseSettings(Dialect.POSTGRESQL, url="x")))
    yield
    mode.reset()


class FakeAudit:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict[str, Any]]] = []

    def submit(self, action: str, outcome: str = "success", **fields: Any) -> None:
        self.events.append((action, outcome, fields))


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> FakeAudit:
    fake = FakeAudit()
    monkeypatch.setattr(audit, "_current", fake)
    return fake


def _config(stub: StubServer, name: str = "stub") -> MCPServerConfig:
    return MCPServerConfig(name=name, transport="http", url=stub.http_url, timeout=15)


def _client(stub: StubServer, name: str = "stub", **kwargs: Any) -> MCPClient:
    return MCPClient(_config(stub, name), **kwargs)


async def _restart(stub: StubServer) -> None:
    await asyncio.to_thread(stub.restart)


def _reopened(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        r
        for r in caplog.records
        if r.name == LOGGER and r.levelno == logging.WARNING and REOPENED in r.getMessage()
    ]


async def _until_lost(client: MCPClient) -> None:
    """Wait for a connection whose transport failed to finish ending."""
    for _ in range(100):
        if client.lost:
            return
        await asyncio.sleep(0.05)
    raise AssertionError("the connection did not end")


def _text(result: dict[str, Any]) -> str:
    return str(result["content"][0]["text"])


class BreakAfterSending(httpx2.AsyncBaseTransport):
    """Sends a ``tools/call`` to the server, then loses its answer (the call ran)."""

    def __init__(self) -> None:
        self._inner = httpx2.AsyncHTTPTransport(trust_env=False)
        self.armed = False

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        response = await self._inner.handle_async_request(request)
        if self.armed and request.method == "POST" and b'"tools/call"' in request.content:
            self.armed = False
            await response.aread()
            await response.aclose()
            raise httpx2.ReadError("connection lost after the request was sent")
        return response

    async def aclose(self) -> None:
        """Kept open: the test reconnects through it (closed by the test)."""


class AnswerWithError(httpx2.AsyncBaseTransport):
    """Lets the server run a ``tools/call``, then answers it with 500 (the call ran)."""

    def __init__(self) -> None:
        self._inner = httpx2.AsyncHTTPTransport(trust_env=False)
        self.armed = False

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        response = await self._inner.handle_async_request(request)
        if self.armed and request.method == "POST" and b'"tools/call"' in request.content:
            self.armed = False
            await response.aread()
            await response.aclose()
            return httpx2.Response(500, request=request)
        return response

    async def aclose(self) -> None:
        await self._inner.aclose()


# -- The client ------------------------------------------------------------------


class TestRestart:
    async def test_a_call_after_a_restart_opens_a_new_session(
        self, stub: StubServer, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.INFO)
        client = _client(stub)
        assert await client.connect()
        try:
            await client.call_tool("echo", {"text": "before"})
            await _restart(stub)
            result = await client.call_tool("echo", {"text": "after"})
        finally:
            await client.disconnect()
        assert result == {
            "content": [{"type": "text", "text": "echo: after"}],
            "isError": False,
        }
        assert stub.calls == ["before", "after"]
        assert stub.opened == 2
        warnings = _reopened(caplog)
        assert len(warnings) == 1
        # The server's name only: never its address, arguments or results.
        assert warnings[0].getMessage() == "MCP server 'stub' lost its session; opening a new one"

    async def test_a_listing_after_a_restart_opens_a_new_session(self, stub: StubServer) -> None:
        client = _client(stub)
        assert await client.connect()
        try:
            await _restart(stub)
            tools = await client.list_tools()
        finally:
            await client.disconnect()
        assert {t["name"] for t in tools} == {"echo", "fail"}
        assert stub.opened == 2

    async def test_a_closed_transport_is_reopened_before_the_call(self, stub: StubServer) -> None:
        client = _client(stub)
        assert await client.connect()
        try:
            await client._connection.close()  # type: ignore[union-attr]
            assert client.lost and not client.connected
            result = await client.call_tool("echo", {"text": "x"})
            listed = await client.list_tools()
        finally:
            await client.disconnect()
        assert _text(result) == "echo: x"
        assert listed
        assert stub.calls == ["x"]
        assert stub.opened == 2

    async def test_a_second_failure_is_reported(
        self, stub: StubServer, caplog: pytest.LogCaptureFixture
    ) -> None:
        client = _client(stub)
        assert await client.connect()
        try:
            await asyncio.to_thread(_stop, stub)  # down, not restarted
            with pytest.raises(RuntimeError, match="could not complete the call"):
                await client.call_tool("echo", {"text": "down"})
            assert len(_reopened(caplog)) == 1  # one attempt, which failed
            with pytest.raises(RuntimeError, match="Not connected"):
                await client.call_tool("echo", {"text": "still down"})
            assert len(_reopened(caplog)) == 2  # still lost: each call tries once
            assert stub.calls == []
            await asyncio.to_thread(stub.restart)  # back up
            result = await client.call_tool("echo", {"text": "up"})
        finally:
            await client.disconnect()
        assert _text(result) == "echo: up"
        assert stub.calls == ["up"]

    async def test_a_disconnected_client_is_not_reopened(self, stub: StubServer) -> None:
        client = _client(stub)
        assert await client.connect()
        await client.disconnect()
        assert not client.lost
        with pytest.raises(RuntimeError, match="Not connected"):
            await client.call_tool("echo", {"text": "x"})
        assert await client.list_tools() == []
        assert stub.opened == 1


class TestNeverTwice:
    async def test_a_call_that_may_have_run_is_not_retried(
        self, stub: StubServer, caplog: pytest.LogCaptureFixture
    ) -> None:
        network = BreakAfterSending()
        client = _client(stub, http_transport=network)
        assert await client.connect()
        try:
            network.armed = True
            with pytest.raises(RuntimeError, match="could not complete the call"):
                await client.call_tool("echo", {"text": "once"})
            assert stub.calls == ["once"]  # it ran, and its answer was lost
            await _until_lost(client)
            again = await client.call_tool("echo", {"text": "next"})
        finally:
            await client.disconnect()
        await network._inner.aclose()
        assert _text(again) == "echo: next"
        assert stub.calls == ["once", "next"]  # "once" ran once, never retried
        assert len(_reopened(caplog)) == 1  # the lost session, re-opened for "next"

    async def test_a_call_that_ran_on_a_dead_session_is_not_retried(
        self, stub: StubServer, caplog: pytest.LogCaptureFixture
    ) -> None:
        network = AnswerWithError()
        client = _client(stub, http_transport=network)
        assert await client.connect()
        try:
            # The session is known gone (as from a 404 to another request), but this
            # call's own POST was answered: the server ran it, so it is not retried.
            client._watch.gone = True  # type: ignore[union-attr]
            network.armed = True
            with pytest.raises(RuntimeError, match="could not complete the call"):
                await client.call_tool("echo", {"text": "ran"})
            assert stub.calls == ["ran"]
            assert len(_reopened(caplog)) == 1  # the dead session is replaced
            after = await client.call_tool("echo", {"text": "after"})
        finally:
            await client.disconnect()
        assert _text(after) == "echo: after"
        assert stub.calls == ["ran", "after"]
        assert stub.opened == 2

    async def test_an_answered_call_is_not_retried(self, stub: StubServer) -> None:
        client = _client(stub)
        assert await client.connect()
        try:
            # The live session answers: an unknown tool, and a tool that fails.
            missing = await client.call_tool("missing", {})
            failed = await client.call_tool("fail", {})
        finally:
            await client.disconnect()
        assert missing["isError"] is True and failed["isError"] is True
        assert stub.opened == 1

    async def test_identical_calls_on_a_dead_session_never_run_twice(
        self, stub: StubServer
    ) -> None:
        client = _client(stub)
        assert await client.connect()
        try:
            await _restart(stub)
            # Two identical calls in flight: their POSTs cannot be told apart, so a
            # call retries only when every matching POST was refused. Whichever way
            # the race goes, each call runs at most once.
            outcomes = await asyncio.gather(
                client.call_tool("echo", {"text": "same"}),
                client.call_tool("echo", {"text": "same"}),
                return_exceptions=True,
            )
            succeeded = [o for o in outcomes if isinstance(o, dict)]
            assert all(_text(o) == "echo: same" for o in succeeded)
            assert len(succeeded) == stub.calls.count("same") <= 2
            after = await client.call_tool("echo", {"text": "after"})
        finally:
            await client.disconnect()
        assert _text(after) == "echo: after"
        assert stub.opened == 2


class TestTicket:
    """The not-run check: proof the server did not run the call, or no retry."""

    def test_only_refused_or_unsent_posts_count_as_not_run(self) -> None:
        ticket = client_module._Ticket("sig")
        assert not ticket.not_run()  # no POST seen: no proof
        ticket.outcomes = ["gone"]
        assert ticket.not_run()
        ticket.outcomes = ["unsent", "gone"]
        assert ticket.not_run()
        for other in ("answered", "broken", "sending"):
            ticket.outcomes = ["gone", other]
            assert not ticket.not_run(), other


class TestConcurrency:
    async def test_concurrent_calls_share_one_new_session(
        self, stub: StubServer, caplog: pytest.LogCaptureFixture
    ) -> None:
        client = _client(stub)
        assert await client.connect()
        try:
            await _restart(stub)
            texts = [f"c{i}" for i in range(6)]
            results = await asyncio.gather(*(client.call_tool("echo", {"text": t}) for t in texts))
        finally:
            await client.disconnect()
        assert [_text(r) for r in results] == [f"echo: {t}" for t in texts]
        assert sorted(stub.calls) == sorted(texts)  # each ran exactly once
        assert stub.opened == 2
        assert len(_reopened(caplog)) == 1


# -- The manager, both modes -------------------------------------------------------


GRANT = frozenset({"spark.mcp.alpha"})


async def _manager(stub: StubServer, *names: str) -> MCPManager:
    manager = MCPManager()
    for name in names:
        manager.add_server(_config(stub, name))
    await manager.connect_all()
    return manager


class TestManager:
    async def test_personal_mode_recovers_calls_and_listings(self, stub: StubServer) -> None:
        manager = await _manager(stub, "alpha")
        try:
            await _restart(stub)
            result = await manager.call_tool("echo", {"text": "p"}, server_name="alpha")
            await manager.servers["alpha"]._connection.close()  # type: ignore[attr-defined]
            manager.invalidate_cache()
            tools = await manager.list_all_tools()
        finally:
            await manager.disconnect_all()
        assert _text(result) == "echo: p"
        assert {t["name"] for t in tools} == {"echo", "fail"}
        assert stub.calls == ["p"]

    async def test_server_mode_recovers_for_a_granted_caller(
        self, stub: StubServer, server_mode: None, recorder: FakeAudit
    ) -> None:
        manager = await _manager(stub, "alpha")
        try:
            await _restart(stub)
            result = await manager.call_tool(
                "echo",
                {"text": "s"},
                server_name="alpha",
                permissions=GRANT,
                user_guid="u-1",
                conversation_id=3,
            )
            manager.invalidate_cache()
            tools = await manager.list_all_tools(permissions=GRANT)
        finally:
            await manager.disconnect_all()
        assert _text(result) == "echo: s"
        assert {t["server"] for t in tools} == {"alpha"}
        # One audit event for the one call, as before: nothing new is audited.
        assert [(a, o) for a, o, _ in recorder.events] == [(audit.MCP_TOOL_CALLED, "success")]
        assert recorder.events[0][2]["user_guid"] == "u-1"

    async def test_server_mode_refuses_before_any_reconnect(
        self, stub: StubServer, server_mode: None
    ) -> None:
        manager = await _manager(stub, "alpha")
        try:
            await _restart(stub)
            with pytest.raises(MCPToolRefused):
                await manager.call_tool(
                    "echo",
                    {"text": "no"},
                    server_name="alpha",
                    permissions=frozenset({"spark.mcp.beta"}),
                    user_guid="u-2",
                )
            assert stub.opened == 1  # refused before the client was asked
            assert await manager.list_all_tools(permissions=None) == []
        finally:
            await manager.disconnect_all()
        assert stub.calls == []

    async def test_a_reconnect_keeps_its_own_server_and_credentials(self, stub: StubServer) -> None:
        manager = await _manager(stub, "alpha", "beta")
        alpha = manager.servers["alpha"]
        beta = manager.servers["beta"]
        assert isinstance(alpha, MCPClient) and isinstance(beta, MCPClient)
        alpha_tokens, alpha_config = alpha._tokens, alpha.config
        beta_connection = beta._connection
        try:
            await _restart(stub)
            await manager.call_tool("echo", {"text": "a"}, server_name="alpha")
            # beta's session is untouched until beta itself is used.
            assert beta._connection is beta_connection
            assert alpha._tokens is alpha_tokens and alpha.config is alpha_config
            assert manager.servers["alpha"] is alpha and manager.servers["beta"] is beta
            await manager.call_tool("echo", {"text": "b"}, server_name="beta")
            assert beta._connection is not beta_connection
        finally:
            await manager.disconnect_all()
        assert stub.calls == ["a", "b"]
        assert stub.opened == 4
