"""How the MCP manager reports a shared server that is not connected, and a sign-in
refused during a call (wave 44 live findings, questions 128 and 129).

Guards under test:

* a shared server that is reconnecting, failed, or whose call was lost mid-way
  answers a tool result (``isError``, ``mcpStatus`` with its state, plain words for
  the model) instead of raising, after noting the loss, so the page's status line can
  appear; a shared server never carries ``signInRequired``;
* a per-user call whose token is refused and whose refresh is refused (conduit drops
  the tokens and the connection is lost) answers ``sign_in_expired`` on that first
  call: in the tool result's ``signInRequired``, in the person's state (what
  ``/mcp/servers`` shows) and in the person's connection, which is closed.

The per-user case runs a live session: the real MCP client over the local stub MCP
server (tests.mcp_stub_server), signed in through the synthetic authorisation server
(tests.mcp_oauth_helpers), with the person's tokens in SPARK's database. Synthetic
only: nothing leaves this machine.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlsplit

import httpx2
import pytest
from conduit.integrations.konfig import KonfigSecretResolver

from spark import mode
from spark.identity import audit
from spark.mcp_integration import manager as manager_module
from spark.mcp_integration.client import MCPClient, MCPServerConfig
from spark.mcp_integration.manager import MCPManager
from spark.mcp_integration.servers import permission_name
from spark.mode import DatabaseSettings, Dialect, Mode, RuntimeSettings
from tests.mcp_oauth_helpers import MemorySecrets, SyntheticAuthServer
from tests.mcp_stub_server import StubServer, serving
from tests.test_mcp_per_user_manager import SEARCH, FakeAudit, SharedClient

pytestmark = pytest.mark.asyncio

REDIRECT = "http://127.0.0.1:22200/mcp/oauth/callback"
GRANT = frozenset({permission_name("docs"), permission_name("search")})


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> FakeAudit:
    fake = FakeAudit()
    monkeypatch.setattr(audit, "_current", fake)
    return fake


@pytest.fixture
def server_mode() -> Iterator[None]:
    mode.configure(RuntimeSettings(Mode.SERVER, DatabaseSettings(Dialect.POSTGRESQL, url="x")))
    yield
    mode.reset()


def _text(result: dict[str, Any]) -> str:
    return str(result["content"][0]["text"])


# -- Shared servers (question 128) ------------------------------------------------------


def _shared(**options: Any) -> MCPManager:
    manager = MCPManager(client_factory=SharedClient, tokens=MemorySecrets(), **options)
    manager.add_server(SEARCH)
    return manager


class TestSharedServerNotConnected:
    @pytest.fixture(autouse=True)
    def slow(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Long enough that a retry never lands inside a test.
        monkeypatch.setattr(manager_module, "backoff", lambda attempt: 60.0)

    async def test_a_failed_server_answers_its_state_instead_of_raising(
        self, recorder: FakeAudit
    ) -> None:
        manager = _shared(reconnect=False)
        manager.servers["search"].down = 1  # type: ignore[attr-defined]
        await manager.connect_all()
        result = await manager.call_tool("look", {}, server_name="search")
        assert result["isError"] is True
        assert result["mcpStatus"] == {"server": "search", "status": "failed"}
        assert "signInRequired" not in result
        assert "'search' is not connected" in _text(result)
        assert "do not guess" in _text(result)
        assert recorder.events[-1][2]["details"]["result"] == "unavailable"

    async def test_a_reconnecting_server_answers_reconnecting(self, recorder: FakeAudit) -> None:
        manager = _shared()
        manager.bind(asyncio.get_running_loop())
        manager.servers["search"].down = 1  # type: ignore[attr-defined]
        await manager.connect_all()
        assert manager.server_status("search")["state"] == "reconnecting"
        result = await manager.call_tool("look", {}, server_name="search")
        assert result["mcpStatus"] == {"server": "search", "status": "reconnecting"}
        assert "reconnecting" in _text(result) and "try again shortly" in _text(result)
        await manager.disconnect_all()

    async def test_a_session_found_gone_is_noted_lost_and_answers_reconnecting(
        self, recorder: FakeAudit
    ) -> None:
        manager = _shared()
        manager.bind(asyncio.get_running_loop())
        await manager.connect_all()
        manager.servers["search"].connected = False  # type: ignore[misc]
        result = await manager.call_tool("look", {}, server_name="search")
        assert result["mcpStatus"] == {"server": "search", "status": "reconnecting"}
        assert audit.MCP_CONNECTION_LOST in recorder.actions()
        assert manager.server_status("search")["state"] == "reconnecting"
        await manager.disconnect_all()

    async def test_a_call_lost_mid_way_is_noted_and_answers_reconnecting(
        self, recorder: FakeAudit
    ) -> None:
        manager = _shared()
        manager.bind(asyncio.get_running_loop())
        await manager.connect_all()
        client = manager.servers["search"]

        async def lost(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            client.connected = False  # type: ignore[misc]
            raise RuntimeError("MCP server 'search' could not complete the call (closed)")

        client.call_tool = lost  # type: ignore[method-assign]
        result = await manager.call_tool("look", {}, server_name="search")
        assert result["isError"] is True
        assert result["mcpStatus"] == {"server": "search", "status": "reconnecting"}
        assert "signInRequired" not in result
        assert audit.MCP_CONNECTION_LOST in recorder.actions()
        called = [e for e in recorder.events if e[0] == audit.MCP_TOOL_CALLED]
        assert called[-1][2]["details"]["result"] == "failed"
        await manager.disconnect_all()

    async def test_a_failing_call_on_a_live_connection_still_raises(
        self, recorder: FakeAudit
    ) -> None:
        manager = _shared()
        manager.bind(asyncio.get_running_loop())
        await manager.connect_all()
        client = manager.servers["search"]

        async def broken(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            raise RuntimeError("MCP server 'search' could not complete the call (timeout)")

        client.call_tool = broken  # type: ignore[method-assign]
        with pytest.raises(RuntimeError, match="timeout"):
            await manager.call_tool("look", {}, server_name="search")
        assert manager.server_status("search")["state"] == "connected"
        await manager.disconnect_all()


# -- A refresh refused during a per-user call (question 129) ---------------------------


class Refusing(httpx2.AsyncBaseTransport):
    """The MCP server's side: answers 401 to any access token in :attr:`refused`.

    Every person's client shares it and the network under it. A client closing its
    transport (on disconnect, or an OAuth client after a sign-in) must not close that
    shared network, or it ends another person's session (:class:`Live` closes it).
    """

    def __init__(self, inner: httpx2.AsyncBaseTransport, origin: str) -> None:
        self._inner = inner
        self.origin = origin
        self.refused: set[str] = set()

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        parts = urlsplit(str(request.url))
        header = request.headers.get("authorization", "")
        token = header.removeprefix("Bearer ").strip()
        if f"{parts.scheme}://{parts.netloc}" == self.origin and token in self.refused:
            await request.aread()
            return httpx2.Response(
                401, headers={"WWW-Authenticate": 'Bearer error="invalid_token"'}
            )
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        """Nothing: the network is shared, and closed by :meth:`Live.close`."""


@pytest.fixture(scope="module")
def stub() -> Iterator[StubServer]:
    with serving() as server_:
        yield server_


def _docs(stub: StubServer) -> MCPServerConfig:
    return MCPServerConfig(
        name="docs",
        transport="http",
        url=stub.http_url,
        auth_type="oauth",
        sign_in_mode="per_user",
        timeout=10,
    )


class Live:
    """A manager whose per-user clients are real, over the stub and the synthetic issuer."""

    def __init__(self, db: Any, stub: StubServer) -> None:
        self.secrets = MemorySecrets()
        self.auth = SyntheticAuthServer(stub.http_url)
        origin = urlsplit(stub.http_url)
        self.network: httpx2.AsyncBaseTransport = httpx2.AsyncHTTPTransport()
        self.server = Refusing(self.network, f"{origin.scheme}://{origin.netloc}")
        self.manager = MCPManager(
            tokens=self.secrets,
            user_client_factory=self.client,
        )
        self.manager.attach_database(db)
        self.manager.add_server(_docs(stub))

    def client(self, config: MCPServerConfig, store: Any) -> MCPClient:
        return MCPClient(
            config,
            secrets=KonfigSecretResolver(self.secrets),
            tokens=store,
            http_transport=self.auth.transport(self.server),
        )

    async def sign_in(self, user: str) -> None:
        manager = self.manager
        store = manager.user_store("docs", user)
        assert store is not None
        maker = self.client(manager.servers["docs"].config, store).oauth_client
        started = await manager.sign_ins.start("docs", maker, REDIRECT, store=store, user_guid=user)
        assert started.state == "redirect"
        callback = self.auth.authorise(str(started.authorization_url))
        outcome = await manager.sign_ins.complete(started.nonce, callback)
        assert outcome.signed_in and outcome.user_guid == user
        assert await manager.user_signed_in("docs", user) == "connected"

    async def close(self) -> None:
        """Close every connection, then the network the clients share."""
        await self.manager.disconnect_all()
        await self.network.aclose()

    def refuse_everything_issued(self) -> None:
        """The MCP server refuses every token issued, and the issuer every refresh."""
        self.server.refused.update(t for t in self.auth.issued if t.startswith("access-"))
        self.auth.refresh_tokens.clear()

    async def call(self, user: str) -> dict[str, Any]:
        return await self.manager.call_tool(
            "echo",
            {"text": "hello"},
            server_name="docs",
            permissions=GRANT,
            user_guid=user,
        )


class TestRefreshRefusedDuringACall:
    async def test_the_first_call_says_sign_in_expired_everywhere(
        self, spark_db: Any, server_mode: None, stub: StubServer, recorder: FakeAudit
    ) -> None:
        live = Live(spark_db, stub)
        live.manager.bind(asyncio.get_running_loop())
        await live.sign_in("ada")
        assert _text(await live.call("ada")) == "echo: hello"

        live.refuse_everything_issued()
        result = await live.call("ada")

        assert result["isError"] is True
        assert result["signInRequired"] == {
            "server": "docs",
            "status": "sign_in_expired",
        }
        assert result["mcpStatus"] == {"server": "docs", "status": "sign_in_expired"}
        assert "sign-in expired" in _text(result)
        status = await live.manager.user_status("docs", "ada")
        assert status["state"] == "sign_in_expired"
        assert status["signed_in"] is False
        assert recorder.events[-1][2]["details"]["result"] == "sign_in_required"
        await live.close()

    async def test_signing_in_again_works_after_the_expiry(
        self, spark_db: Any, server_mode: None, stub: StubServer, recorder: FakeAudit
    ) -> None:
        live = Live(spark_db, stub)
        live.manager.bind(asyncio.get_running_loop())
        await live.sign_in("ada")
        live.refuse_everything_issued()
        await live.call("ada")
        await live.sign_in("ada")
        assert _text(await live.call("ada")) == "echo: hello"
        assert (await live.manager.user_status("docs", "ada"))["state"] == "connected"
        await live.close()

    async def test_another_person_is_untouched(
        self, spark_db: Any, server_mode: None, stub: StubServer, recorder: FakeAudit
    ) -> None:
        live = Live(spark_db, stub)
        live.manager.bind(asyncio.get_running_loop())
        await live.sign_in("ada")
        live.refuse_everything_issued()
        await live.sign_in("bob")
        assert (await live.call("ada"))["signInRequired"]["status"] == "sign_in_expired"
        assert _text(await live.call("bob")) == "echo: hello"
        await live.close()


class Tracking(httpx2.AsyncBaseTransport):
    """A transport that records whether anything closed it."""

    def __init__(self, inner: httpx2.AsyncBaseTransport) -> None:
        self._inner = inner
        self.closed = False

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        self.closed = True
        await self._inner.aclose()


class TestEachPersonsConnectionIsTheirOwn:
    """One person's client closing its transport leaves everyone else's open.

    In production each client builds its own network transport. The live tests share
    one between every person's client, so a client closing its own transport must not
    close the shared one: that would end another person's session mid-call, depending
    on timing, and make the expiry tests order dependent.
    """

    async def test_a_client_closing_its_transport_leaves_the_network_open(
        self, spark_db: Any, server_mode: None, stub: StubServer
    ) -> None:
        live = Live(spark_db, stub)
        network = Tracking(live.network)
        live.network = network
        live.server = Refusing(network, live.server.origin)
        transport = live.auth.transport(live.server)
        await transport.aclose()
        assert network.closed is False
        await live.close()
        assert network.closed is True

    async def test_one_person_signing_out_leaves_the_other_connected(
        self, spark_db: Any, server_mode: None, stub: StubServer, recorder: FakeAudit
    ) -> None:
        live = Live(spark_db, stub)
        live.manager.bind(asyncio.get_running_loop())
        await live.sign_in("ada")
        await live.sign_in("bob")
        assert _text(await live.call("bob")) == "echo: hello"
        assert await live.manager.remove_user_tokens("docs", "ada", reason="test", revoke=False)
        assert _text(await live.call("bob")) == "echo: hello"
        await live.close()
