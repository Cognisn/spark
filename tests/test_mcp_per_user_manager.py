"""The MCP manager with per-user servers, connection states and reconnection.

Guards under test: a per-user server is called through the caller's own connection
and tokens; a call without a person is refused; someone not signed in, or whose
sign-in was refused, gets a ``signInRequired`` result and plain words for the model
instead of an error; a person no longer granted the server loses their tokens;
removing the server or changing its address removes everyone's tokens; shared
servers keep working and say their state instead of only "not connected"; a lost
or refused connection is retried with backoff, audited, and given up after the
limit; personal mode never treats a server as per-user.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from conduit.core.backends import TokenSet
from pydantic import SecretStr

from spark import mode
from spark.database import mcp_tokens as repo
from spark.identity import audit
from spark.mcp_integration import manager as manager_module
from spark.mcp_integration.client import MCPServerConfig, conduit_name
from spark.mcp_integration.manager import MCPManager, MCPToolRefused
from spark.mcp_integration.servers import permission_name
from spark.mode import DatabaseSettings, Dialect, Mode, RuntimeSettings
from tests.mcp_oauth_helpers import MemorySecrets

pytestmark = pytest.mark.asyncio

DOCS = MCPServerConfig(
    name="docs",
    transport="http",
    url="https://docs.example.com/mcp",
    auth_type="oauth",
    sign_in_mode="per_user",
)
SEARCH = MCPServerConfig(name="search", transport="http", url="https://search.example.com/mcp")
GRANT = frozenset({permission_name("docs"), permission_name("search")})
KEY = f"mcp:{conduit_name('docs')}"


class UserClient:
    """One person's client of a per-user server: connects only with their tokens."""

    made: list[UserClient] = []

    def __init__(self, config: MCPServerConfig, store: Any) -> None:
        self.config = config
        self.name = config.name
        self._tokens = store
        self.is_oauth = True
        self.connected = False
        self.last_failure: str | None = None
        self.calls: list[str] = []
        self.refuse_calls = False
        UserClient.made.append(self)

    @property
    def user(self) -> str:
        return str(self._tokens.user_guid)

    async def connect(self) -> bool:
        tokens = await self._tokens.get(KEY)
        if tokens is None:
            self.last_failure = "sign_in_required"
            return False
        self.connected = True
        return True

    async def disconnect(self) -> None:
        self.connected = False

    async def list_tools(self) -> list[dict[str, Any]]:
        return [{"name": "find", "description": "", "inputSchema": {}, "server": self.name}]

    async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if self.refuse_calls:
            self.last_failure = "token_rejected"
            self.connected = False
            raise RuntimeError("refused")
        tokens = await self._tokens.get(KEY)
        self.calls.append(tokens.access_token.get_secret_value())
        return {"content": [{"type": "text", "text": self.user}], "isError": False}


class SharedClient:
    """A shared server's client; ``down`` makes connections fail."""

    def __init__(self, config: MCPServerConfig) -> None:
        self.config = config
        self.name = config.name
        self.connected = False
        self.down = 0  # connections that fail before one succeeds
        self.connects = 0
        self.last_failure: str | None = None

    async def connect(self) -> bool:
        self.connects += 1
        if self.down:
            self.down -= 1
            self.last_failure = "unreachable"
            return False
        self.connected = True
        return True

    async def disconnect(self) -> None:
        self.connected = False

    async def list_tools(self) -> list[dict[str, Any]]:
        return [{"name": "look", "description": "", "inputSchema": {}, "server": self.name}]

    async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if not self.connected:
            raise RuntimeError("closed")
        return {"content": [{"type": "text", "text": "ok"}], "isError": False}


class FakeAudit:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict[str, Any]]] = []

    def submit(self, action: str, outcome: str = "success", **fields: Any) -> None:
        self.events.append((action, outcome, fields))

    def actions(self) -> list[str]:
        return [e[0] for e in self.events]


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


def _manager(db: Any, *configs: MCPServerConfig, **options: Any) -> MCPManager:
    UserClient.made = []
    secrets = MemorySecrets()
    manager = MCPManager(
        client_factory=SharedClient,
        tokens=secrets,
        user_client_factory=UserClient,
        **options,
    )
    manager.attach_database(db)
    for config in configs:
        manager.add_server(config)
    return manager


async def _sign_in(manager: MCPManager, user: str, server: str = "docs") -> None:
    store = manager.user_store(server, user)
    assert store is not None
    # In a task of its own, as a sign-in's callback is: no earlier read to compare with.
    put = store.put(
        KEY,
        TokenSet(
            access_token=SecretStr(f"access-{user}-dev-only"),
            refresh_token=SecretStr(f"refresh-{user}-dev-only"),
            expires_at=None,
        ),
    )
    await asyncio.create_task(put)


def _text(result: dict[str, Any]) -> str:
    return str(result["content"][0]["text"])


class TestPerUserCalls:
    async def test_each_caller_uses_their_own_connection(
        self, spark_db: Any, server_mode: None, recorder: FakeAudit
    ) -> None:
        manager = _manager(spark_db, DOCS)
        await _sign_in(manager, "ada")
        await _sign_in(manager, "bob")
        a = await manager.call_tool(
            "find", {}, server_name="docs", permissions=GRANT, user_guid="ada"
        )
        b = await manager.call_tool(
            "find", {}, server_name="docs", permissions=GRANT, user_guid="bob"
        )
        assert (_text(a), _text(b)) == ("ada", "bob")
        by_user = {c.user: c.calls for c in UserClient.made if c.calls}
        assert by_user == {
            "ada": ["access-ada-dev-only"],
            "bob": ["access-bob-dev-only"],
        }
        await manager.disconnect_all()

    async def test_a_call_without_a_person_is_refused(
        self, spark_db: Any, server_mode: None, recorder: FakeAudit
    ) -> None:
        manager = _manager(spark_db, DOCS)
        await _sign_in(manager, "ada")
        with pytest.raises(MCPToolRefused):
            await manager.call_tool("find", {}, server_name="docs", permissions=GRANT)
        assert UserClient.made == []

    async def test_not_signed_in_answers_sign_in_required(
        self, spark_db: Any, server_mode: None, recorder: FakeAudit
    ) -> None:
        manager = _manager(spark_db, DOCS)
        result = await manager.call_tool(
            "find", {}, server_name="docs", permissions=GRANT, user_guid="cy"
        )
        assert result["isError"] is True
        assert result["signInRequired"] == {"server": "docs", "status": "not_signed_in"}
        assert "sign in to 'docs'" in _text(result) and "Do not retry" in _text(result)
        assert recorder.events[-1][2]["details"]["result"] == "sign_in_required"

    async def test_tokens_refused_mid_call_answer_sign_in_expired(
        self, spark_db: Any, server_mode: None, recorder: FakeAudit
    ) -> None:
        manager = _manager(spark_db, DOCS)
        await _sign_in(manager, "ada")
        await manager.connect_user("docs", "ada")
        UserClient.made[-1].refuse_calls = True
        result = await manager.call_tool(
            "find", {}, server_name="docs", permissions=GRANT, user_guid="ada"
        )
        assert result["signInRequired"]["status"] == "sign_in_expired"

    async def test_an_expired_sign_in_shows_expired_until_they_sign_in(
        self, spark_db: Any, server_mode: None, recorder: FakeAudit
    ) -> None:
        manager = _manager(spark_db, DOCS)
        await _sign_in(manager, "ada")
        await manager.connect_user("docs", "ada")
        UserClient.made[-1].refuse_calls = True
        await manager.call_tool("find", {}, server_name="docs", permissions=GRANT, user_guid="ada")
        await repo.delete_tokens(spark_db, "ada", "docs")  # conduit dropped them
        assert (await manager.user_status("docs", "ada"))["state"] == "sign_in_expired"
        await _sign_in(manager, "ada")
        assert await manager.user_signed_in("docs", "ada") == "connected"
        await manager.disconnect_all()

    async def test_someone_no_longer_granted_loses_their_tokens(
        self, spark_db: Any, server_mode: None, recorder: FakeAudit
    ) -> None:
        manager = _manager(spark_db, DOCS)
        await _sign_in(manager, "ada")
        with pytest.raises(MCPToolRefused):
            await manager.call_tool(
                "find",
                {},
                server_name="docs",
                permissions=frozenset({permission_name("search")}),
                user_guid="ada",
            )
        for _ in range(50):
            if await repo.get_tokens(spark_db, "ada", "docs") is None:
                break
            await asyncio.sleep(0.01)
        assert await repo.get_tokens(spark_db, "ada", "docs") is None
        assert audit.MCP_OAUTH_USER_REVOKED in recorder.actions()

    async def test_the_tool_list_is_listed_through_a_signed_in_person(
        self, spark_db: Any, server_mode: None, recorder: FakeAudit
    ) -> None:
        manager = _manager(spark_db, DOCS)
        assert await manager.list_all_tools(permissions=GRANT) == []
        await _sign_in(manager, "ada")
        manager.invalidate_cache()
        manager._discovery_tried.clear()
        tools = await manager.list_all_tools(permissions=GRANT)
        assert [(t["name"], t["server"]) for t in tools] == [("find", "docs")]
        await manager.disconnect_all()

    async def test_an_action_manager_does_not_list_through_others(
        self, spark_db: Any, server_mode: None, recorder: FakeAudit
    ) -> None:
        manager = _manager(spark_db, DOCS, discover_with_others=False)
        await _sign_in(manager, "ada")
        assert await manager.list_all_tools(permissions=GRANT) == []
        assert UserClient.made == []

    async def test_the_least_recently_used_idle_connection_makes_room(
        self, spark_db: Any, server_mode: None, recorder: FakeAudit
    ) -> None:
        manager = _manager(spark_db, DOCS, max_user_connections=2)
        for user in ("ada", "bob", "cy"):
            await _sign_in(manager, user)
            assert await manager.connect_user("docs", user) == "connected"
        open_ = sorted(k[1] for k in manager._user_links)
        assert open_ == ["bob", "cy"]
        await manager.disconnect_all()

    async def test_every_connection_in_use_answers_busy(
        self, spark_db: Any, server_mode: None, recorder: FakeAudit
    ) -> None:
        manager = _manager(spark_db, DOCS, max_user_connections=1)
        await _sign_in(manager, "ada")
        await _sign_in(manager, "bob")
        await manager.connect_user("docs", "ada")
        manager._user_links[("docs", "ada")].in_use = 1
        result = await manager.call_tool(
            "find", {}, server_name="docs", permissions=GRANT, user_guid="bob"
        )
        assert result["mcpStatus"]["status"] == "busy" and "signInRequired" not in result
        manager._user_links[("docs", "ada")].in_use = 0
        await manager.disconnect_all()

    async def test_idle_connections_close(
        self, spark_db: Any, server_mode: None, recorder: FakeAudit
    ) -> None:
        now = [1000.0]
        manager = _manager(spark_db, DOCS, idle_seconds=600, clock=lambda: now[0])
        await _sign_in(manager, "ada")
        await manager.connect_user("docs", "ada")
        now[0] += 601
        await manager.maintain_once()
        assert manager._user_links == {}

    async def test_status_for_a_person(
        self, spark_db: Any, server_mode: None, recorder: FakeAudit
    ) -> None:
        manager = _manager(spark_db, DOCS)
        assert (await manager.user_status("docs", "ada"))["state"] == "not_signed_in"
        await _sign_in(manager, "ada")
        shown = await manager.user_status("docs", "ada")
        assert shown["state"] == "signed_in" and shown["signed_in"] is True
        await manager.connect_user("docs", "ada")
        assert (await manager.user_status("docs", "ada"))["state"] == "connected"
        await manager.disconnect_all()


class TestRemoval:
    async def test_removing_the_server_removes_everyones_tokens(
        self, spark_db: Any, server_mode: None, recorder: FakeAudit
    ) -> None:
        manager = _manager(spark_db, DOCS, SEARCH)
        await _sign_in(manager, "ada")
        await _sign_in(manager, "bob")
        await manager.reconcile([SEARCH])
        assert await repo.server_sign_ins(spark_db, "docs") == []
        revoked = [e for e in recorder.events if e[0] == audit.MCP_OAUTH_USER_REVOKED]
        assert sorted(e[2]["user_guid"] for e in revoked) == ["ada", "bob"]
        await manager.disconnect_all()

    async def test_a_new_address_removes_everyones_tokens(
        self, spark_db: Any, server_mode: None, recorder: FakeAudit
    ) -> None:
        manager = _manager(spark_db, DOCS)
        await _sign_in(manager, "ada")
        moved = MCPServerConfig(
            name="docs",
            transport="http",
            url="https://elsewhere.example.com/mcp",
            auth_type="oauth",
            sign_in_mode="per_user",
        )
        await manager.reconcile([moved])
        assert await repo.get_tokens(spark_db, "ada", "docs") is None
        await manager.disconnect_all()

    async def test_switching_to_shared_removes_everyones_tokens(
        self, spark_db: Any, server_mode: None, recorder: FakeAudit
    ) -> None:
        manager = _manager(spark_db, DOCS)
        await _sign_in(manager, "ada")
        shared = MCPServerConfig(
            name="docs",
            transport="http",
            url="https://docs.example.com/mcp",
            auth_type="oauth",
            sign_in_mode="shared",
        )
        await manager.reconcile([shared])
        assert await repo.get_tokens(spark_db, "ada", "docs") is None
        await manager.disconnect_all()

    async def test_an_unrelated_change_keeps_the_tokens(
        self, spark_db: Any, server_mode: None, recorder: FakeAudit
    ) -> None:
        manager = _manager(spark_db, DOCS)
        await _sign_in(manager, "ada")
        slower = MCPServerConfig(
            name="docs",
            transport="http",
            url="https://docs.example.com/mcp",
            auth_type="oauth",
            sign_in_mode="per_user",
            timeout=60,
        )
        await manager.reconcile([slower])
        assert await repo.get_tokens(spark_db, "ada", "docs") is not None
        await manager.disconnect_all()

    async def test_sign_out_removes_only_that_person(
        self, spark_db: Any, server_mode: None, recorder: FakeAudit
    ) -> None:
        manager = _manager(spark_db, DOCS)
        await _sign_in(manager, "ada")
        await _sign_in(manager, "bob")
        assert await manager.remove_user_tokens("docs", "ada", reason="signed_out")
        assert await repo.get_tokens(spark_db, "ada", "docs") is None
        assert await repo.get_tokens(spark_db, "bob", "docs") is not None
        assert not await manager.remove_user_tokens("docs", "ada", reason="signed_out")


class TestSharedServers:
    async def test_not_connected_names_the_state(self, spark_db: Any, recorder: FakeAudit) -> None:
        manager = _manager(spark_db, SEARCH, reconnect=False)
        client = manager.servers["search"]
        client.down = 1  # type: ignore[attr-defined]
        await manager.connect_all()
        result = await manager.call_tool("look", {}, server_name="search")
        assert result["isError"] is True
        assert result["mcpStatus"] == {"server": "search", "status": "failed"}
        assert "not connected" in _text(result) and "do not guess" in _text(result)
        assert manager.server_status("search")["state"] == "failed"

    async def test_personal_mode_never_treats_a_server_as_per_user(
        self, spark_db: Any, recorder: FakeAudit
    ) -> None:
        manager = _manager(spark_db, DOCS)
        assert manager.per_user("docs") is False
        assert await manager.connect_all() == {"docs": True}
        await manager.disconnect_all()


class TestReconnection:
    @pytest.fixture(autouse=True)
    def quick(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(manager_module, "backoff", lambda attempt: 0.01)

    async def _settle(self, manager: MCPManager, name: str, want: str) -> None:
        for _ in range(200):
            if manager.server_status(name)["state"] == want:
                return
            await asyncio.sleep(0.01)
        raise AssertionError(manager.server_status(name))

    async def test_a_server_that_does_not_connect_is_retried_and_restored(
        self, spark_db: Any, recorder: FakeAudit
    ) -> None:
        manager = _manager(spark_db, SEARCH)
        manager.bind(asyncio.get_running_loop())
        client = manager.servers["search"]
        client.down = 3  # type: ignore[attr-defined]
        assert await manager.connect_all() == {"search": False}
        assert manager.server_status("search")["state"] == "reconnecting"
        await self._settle(manager, "search", "connected")
        assert client.connects == 4  # type: ignore[attr-defined]
        assert audit.MCP_CONNECTION_RESTORED in recorder.actions()
        await manager.disconnect_all()

    async def test_a_lost_connection_is_audited_and_reconnected(
        self, spark_db: Any, recorder: FakeAudit
    ) -> None:
        manager = _manager(spark_db, SEARCH)
        manager.bind(asyncio.get_running_loop())
        await manager.connect_all()
        client = manager.servers["search"]
        client.connected = False  # type: ignore[misc]
        result = await manager.call_tool("look", {}, server_name="search")
        assert result["mcpStatus"] == {"server": "search", "status": "reconnecting"}
        await self._settle(manager, "search", "connected")
        assert audit.MCP_CONNECTION_RESTORED in recorder.actions()
        await manager.disconnect_all()

    async def test_maintenance_reconnects_a_lost_session(
        self, spark_db: Any, recorder: FakeAudit
    ) -> None:
        manager = _manager(spark_db, SEARCH)
        manager.bind(asyncio.get_running_loop())
        await manager.connect_all()
        client = manager.servers["search"]
        client.connected = False  # type: ignore[misc]
        client.lost = True  # type: ignore[attr-defined]
        await manager.maintain_once()
        assert audit.MCP_CONNECTION_LOST in recorder.actions()
        client.lost = False  # type: ignore[attr-defined]
        await self._settle(manager, "search", "connected")
        await manager.disconnect_all()

    async def test_it_gives_up_after_the_limit_and_says_so(
        self, spark_db: Any, recorder: FakeAudit
    ) -> None:
        now = [0.0]

        def clock() -> float:
            now[0] += 400.0  # each look at the clock is 400 s later
            return now[0]

        manager = _manager(spark_db, SEARCH, clock=clock)
        manager.bind(asyncio.get_running_loop())
        client = manager.servers["search"]
        client.down = 1000  # type: ignore[attr-defined]
        await manager.connect_all()
        await self._settle(manager, "search", "failed")
        assert audit.MCP_CONNECTION_FAILED in recorder.actions()
        assert 1 < client.connects < 10  # type: ignore[attr-defined]
        await manager.disconnect_all()

    async def test_refused_tokens_are_not_retried(self, spark_db: Any, recorder: FakeAudit) -> None:
        manager = _manager(spark_db, SEARCH)
        manager.bind(asyncio.get_running_loop())
        client = manager.servers["search"]
        client.down = 1  # type: ignore[attr-defined]

        async def refused() -> bool:
            client.connects += 1  # type: ignore[attr-defined]
            client.last_failure = "sign_in_required"  # type: ignore[attr-defined]
            return False

        client.connect = refused  # type: ignore[method-assign]
        await manager.connect_all()
        await asyncio.sleep(0.05)
        assert manager.server_status("search")["state"] == "not_signed_in"
        assert client.connects == 1  # type: ignore[attr-defined]
        await manager.disconnect_all()


async def test_backoff_doubles_and_caps() -> None:
    from spark.mcp_integration.status import BACKOFF_CAP, backoff

    assert [backoff(n, lambda: 0.5) for n in (1, 2, 3)] == [2.0, 4.0, 8.0]
    assert backoff(30, lambda: 0.5) == BACKOFF_CAP
    assert backoff(1, lambda: 0.0) == pytest.approx(1.6)
    assert backoff(1, lambda: 1.0) == pytest.approx(2.4)
