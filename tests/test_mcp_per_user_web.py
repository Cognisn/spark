"""Per-user MCP sign-in through the web interface (server mode, PostgreSQL, warden).

Guards under test: a person sees and signs in to only the servers their roles are
granted; a server not granted answers 404 and an API key 403; a sign-in stores
tokens for the person who started it, whoever's browser brings the callback; a
callback without the binding cookie stores nothing; signing out removes only the
caller's sign-in; the administrator's list of who is signed in names people and
never shows a token, and revoking one person removes only theirs; the settings API
stays an administrator's; a callback reaching another replica is handed to the
replica holding the sign-in and completes there; a deactivated person's tokens are
swept; rotating the data key reseals every sign-in.

The authorisation server is the synthetic one (tests.mcp_oauth_helpers); each
person's MCP connection is a stand-in that connects only with their stored tokens.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import ExitStack
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from spark.database import mcp_tokens as repo
from spark.identity.permissions import ADMINISTRATOR, API_KEYS, AUDITOR, USER
from spark.mcp_integration import oauth
from spark.mcp_integration.client import MCPClient, MCPServerConfig, conduit_name
from spark.mcp_integration.manager import MCPManager
from spark.mcp_integration.runtime import MCPRuntime
from spark.mcp_integration.servers import to_config
from spark.mode import DatabaseSettings
from tests.identity_web_helpers import (
    PUBLIC,
    another_client,
    make_user,
    runtime,
    server_client,
    sign_in,
    write_config,
)
from tests.mcp_oauth_helpers import SyntheticAuthServer
from tests.test_user_scoping_web import FETCH, server_db  # noqa: F401 - fixture

pytestmark = pytest.mark.postgres

URL = "https://docs.example.com/mcp"
KEY = f"mcp:{conduit_name('docs')}"
SERVERS = [
    {
        "name": "docs",
        "transport": "http",
        "url": URL,
        "auth_type": "oauth",
        "sign_in_mode": "per_user",
        "roles": [USER],
    },
    {
        "name": "search",
        "transport": "http",
        "url": "https://s.example.com/mcp",
        "roles": [USER],
    },
]


class PersonClient:
    """One person's connection: real OAuth through conduit, a stand-in MCP session."""

    def __init__(self, config: MCPServerConfig, store: Any, auth: SyntheticAuthServer) -> None:
        self.config = config
        self.name = config.name
        self._tokens = store
        self._auth = auth
        self.is_oauth = True
        self.connected = False
        self.last_failure: str | None = None

    def oauth_client(self, sign_in: Any) -> Any:
        real = MCPClient(self.config, tokens=self._tokens, http_transport=self._auth.transport())
        return real.oauth_client(sign_in)

    async def revoke(self, tokens: Any) -> bool:
        real = MCPClient(self.config, tokens=self._tokens, http_transport=self._auth.transport())
        return await real.revoke(tokens)

    async def connect(self) -> bool:
        if self._tokens is None or await self._tokens.get(KEY) is None:
            self.last_failure = "sign_in_required"
            return False
        self.connected = True
        return True

    async def disconnect(self) -> None:
        self.connected = False

    async def list_tools(self) -> list[dict[str, Any]]:
        return [{"name": "find", "description": "", "inputSchema": {}, "server": self.name}]

    async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return {"content": [{"type": "text", "text": "ok"}], "isError": False}


class SharedClient:
    def __init__(self, config: MCPServerConfig) -> None:
        self.config = config
        self.name = config.name
        self.connected = False

    async def connect(self) -> bool:
        self.connected = True
        return True

    async def disconnect(self) -> None:
        self.connected = False

    async def list_tools(self) -> list[dict[str, Any]]:
        return []

    async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return {"content": [], "isError": False}


def _install(client: TestClient, auth: SyntheticAuthServer) -> MCPManager:
    app: Any = client.app
    source = app.state.instance_settings

    async def store() -> None:
        await source.set("mcp.servers", SERVERS, actor="test")

    client.portal.call(store)  # type: ignore[attr-defined]
    secrets = app.state.ctx.secrets
    manager = MCPManager(
        SharedClient,
        tokens=secrets,
        user_client_factory=lambda config, store: PersonClient(config, store, auth),
    )
    for entry in SERVERS:
        manager.add_server(to_config(entry, None))
    manager.attach_app(app.state)
    runtime_ = MCPRuntime.start(manager)
    app.state.mcp_runtime = runtime_
    app.state._mcp_loop = runtime_.loop
    app.state.mcp_manager = manager
    runtime_.connect_all()
    return manager


@pytest.fixture
def config(tmp_path: Path) -> Path:
    return write_config(tmp_path / "config.yaml")


@pytest.fixture
def auth() -> SyntheticAuthServer:
    server = SyntheticAuthServer(URL)
    server.revocation = True
    return server


@pytest.fixture
def site(
    config: Path,
    server_db: DatabaseSettings,
    auth: SyntheticAuthServer,
) -> Iterator[TestClient]:
    with server_client(config, server_db) as client:
        _install(client, auth)
        yield client


def _person(site: TestClient, email: str, *roles: str) -> tuple[TestClient, str]:
    make_user(site, email, *roles)
    browser = another_client(site)
    assert sign_in(browser, email).status_code == 303
    guid = browser.get("/auth/session", headers=FETCH).json()["user_guid"]
    return browser, str(guid)


def _db(site: TestClient) -> Any:
    return site.app.state.sync_db  # type: ignore[attr-defined]


def _tokens(site: TestClient, guid: str) -> Any:
    return _db(site).call(repo.get_tokens, guid, "docs")


def _start(browser: TestClient, auth: SyntheticAuthServer) -> tuple[str, dict[str, str]]:
    """Start the browser's sign-in to docs: the callback address and the cookies set."""
    resp = browser.post("/mcp/servers/docs/sign-in")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "redirect"
    cookies = {k: v for k, v in resp.cookies.items() if k.startswith(oauth.BINDING_COOKIE)}
    assert len(cookies) == 1
    (name,) = cookies
    assert (
        name.startswith(f"{oauth.BINDING_COOKIE}-") and len(name) == len(oauth.BINDING_COOKIE) + 13
    )
    return auth.authorise(body["authorization_url"]), cookies


def _callback(browser: TestClient, url: str) -> Any:
    parts = urlsplit(url)
    return browser.get(f"{parts.path}?{parts.query}", follow_redirects=False)


def _state(browser: TestClient, name: str = "docs") -> dict[str, Any]:
    servers = browser.get("/mcp/servers", headers=FETCH).json()
    return next(s for s in servers if s["name"] == name)


def _signed_in(site: TestClient, auth: SyntheticAuthServer, email: str) -> tuple[TestClient, str]:
    browser, guid = _person(site, email, USER)
    url, _ = _start(browser, auth)
    resp = _callback(browser, url)
    assert resp.status_code == 200, resp.text
    return browser, guid


class TestMyServers:
    def test_a_person_sees_only_their_granted_servers(
        self, site: TestClient, auth: SyntheticAuthServer
    ) -> None:
        ada, _ = _person(site, "ada@example.com", USER)
        listed = ada.get("/mcp/servers", headers=FETCH).json()
        assert [(s["name"], s["sign_in_mode"]) for s in listed] == [
            ("docs", "per_user"),
            ("search", "shared"),
        ]
        assert _state(ada)["status"]["state"] == "not_signed_in"
        cy, _ = _person(site, "cy@example.com", AUDITOR)
        assert cy.get("/mcp/servers", headers=FETCH).json() == []

    def test_a_server_not_granted_answers_404(
        self, site: TestClient, auth: SyntheticAuthServer
    ) -> None:
        cy, _ = _person(site, "cy@example.com", AUDITOR)
        assert cy.post("/mcp/servers/docs/sign-in").status_code == 404
        assert cy.post("/mcp/servers/docs/sign-out").status_code == 404
        assert auth.codes == {}

    def test_signed_out_answers_401(self, site: TestClient) -> None:
        stranger = TestClient(site.app, base_url=PUBLIC)
        stranger.portal = site.portal  # type: ignore[attr-defined]
        resp = stranger.get("/mcp/servers", headers=FETCH)
        assert resp.status_code == 401

    def test_an_api_key_is_refused(self, site: TestClient) -> None:
        user_id = make_user(site, "key@example.com", USER)
        keys = runtime(site).identity.api_keys

        async def create() -> str:
            new = await keys.create(user_id, "test key", {API_KEYS}, actor="test")
            return str(new.key)

        key: str = site.portal.call(create)  # type: ignore[attr-defined]
        bearer = TestClient(site.app, base_url=PUBLIC)
        bearer.portal = site.portal  # type: ignore[attr-defined]
        headers = {"Authorization": f"Bearer {key}", **FETCH}
        assert bearer.get("/mcp/servers", headers=headers).status_code == 403
        assert bearer.post("/mcp/servers/docs/sign-in", headers=headers).status_code == 403

    def test_a_shared_server_has_no_personal_sign_in(self, site: TestClient) -> None:
        ada, _ = _person(site, "ada@example.com", USER)
        assert ada.post("/mcp/servers/search/sign-in").status_code == 400


class TestSignIn:
    def test_the_sign_in_stores_tokens_for_the_person_alone(
        self, site: TestClient, auth: SyntheticAuthServer
    ) -> None:
        ada, ada_guid = _signed_in(site, auth, "ada@example.com")
        bob, bob_guid = _person(site, "bob@example.com", USER)
        assert _tokens(site, ada_guid) is not None
        assert _tokens(site, bob_guid) is None
        assert _state(ada)["status"]["state"] in ("connected", "signed_in")
        assert _state(bob)["status"]["state"] == "not_signed_in"

    def test_nothing_secret_reaches_a_page(
        self, site: TestClient, auth: SyntheticAuthServer
    ) -> None:
        ada, guid = _signed_in(site, auth, "ada@example.com")
        root, _ = _person(site, "root@example.com", ADMINISTRATOR)
        pages = [
            ada.get("/mcp/servers", headers=FETCH).text,
            root.get("/settings/mcp/api/docs/users", headers=FETCH).text,
            root.get("/settings/mcp/api/list", headers=FETCH).text,
        ]
        for value in auth.issued:
            assert all(value not in page for page in pages)

    def test_a_callback_without_the_cookie_stores_nothing(
        self, site: TestClient, auth: SyntheticAuthServer
    ) -> None:
        ada, guid = _person(site, "ada@example.com", USER)
        url, _ = _start(ada, auth)
        bob, bob_guid = _person(site, "bob@example.com", USER)
        resp = _callback(bob, url)
        assert resp.status_code == 400
        assert _tokens(site, guid) is None and _tokens(site, bob_guid) is None

    def test_a_callback_in_another_persons_browser_signs_in_only_the_starter(
        self, site: TestClient, auth: SyntheticAuthServer
    ) -> None:
        ada, ada_guid = _person(site, "ada@example.com", USER)
        url, cookies = _start(ada, auth)
        bob, bob_guid = _person(site, "bob@example.com", USER)
        for name, value in cookies.items():
            bob.cookies.set(name, value, path=oauth.CALLBACK_PATH)
        assert _callback(bob, url).status_code == 200
        assert _tokens(site, ada_guid) is not None
        assert _tokens(site, bob_guid) is None

    def test_the_callback_clears_the_binding_cookie(
        self, site: TestClient, auth: SyntheticAuthServer
    ) -> None:
        ada, _ = _person(site, "ada@example.com", USER)
        url, cookies = _start(ada, auth)
        resp = _callback(ada, url)
        cleared = [h for k, h in resp.headers.multi_items() if k.lower() == "set-cookie"]
        (name,) = cookies
        assert any(h.startswith(f"{name}=") and "Max-Age=0" in h for h in cleared)

    def test_sign_out_removes_only_the_callers_sign_in(
        self, site: TestClient, auth: SyntheticAuthServer
    ) -> None:
        ada, ada_guid = _signed_in(site, auth, "ada@example.com")
        bob, bob_guid = _signed_in(site, auth, "bob@example.com")
        assert ada.post("/mcp/servers/docs/sign-out").status_code == 200
        assert _tokens(site, ada_guid) is None
        assert _tokens(site, bob_guid) is not None
        assert _state(ada)["status"]["state"] == "not_signed_in"
        assert len(auth.revoked) == 1


class TestAdministration:
    def test_the_administrator_sees_names_and_revokes_one_person(
        self, site: TestClient, auth: SyntheticAuthServer
    ) -> None:
        _, ada_guid = _signed_in(site, auth, "ada@example.com")
        _, bob_guid = _signed_in(site, auth, "bob@example.com")
        root, _ = _person(site, "root@example.com", ADMINISTRATOR)
        listed = root.get("/settings/mcp/api/docs/users", headers=FETCH).json()
        assert sorted(p["name"] for p in listed) == [
            "ada@example.com",
            "bob@example.com",
        ]
        assert set(listed[0]) == {
            "user_guid",
            "name",
            "state",
            "signed_in_at",
            "refreshed_at",
            "last_used_at",
            "expires_at",
        }
        resp = root.post(f"/settings/mcp/api/docs/users/{ada_guid}/revoke")
        assert resp.status_code == 200
        assert _tokens(site, ada_guid) is None and _tokens(site, bob_guid) is not None
        again = root.post(f"/settings/mcp/api/docs/users/{ada_guid}/revoke")
        assert again.status_code == 404

    def test_a_person_may_not_use_the_administrators_routes(
        self, site: TestClient, auth: SyntheticAuthServer
    ) -> None:
        ada, ada_guid = _signed_in(site, auth, "ada@example.com")
        assert ada.get("/settings/mcp/api/docs/users", headers=FETCH).status_code == 403
        resp = ada.post(f"/settings/mcp/api/docs/users/{ada_guid}/revoke")
        assert resp.status_code == 403
        assert ada.post("/settings/mcp/api/token-key/rotate").status_code == 403
        assert _tokens(site, ada_guid) is not None

    def test_the_administrator_cannot_sign_in_for_everyone(
        self, site: TestClient, auth: SyntheticAuthServer
    ) -> None:
        root, _ = _person(site, "root@example.com", ADMINISTRATOR)
        resp = root.post("/settings/mcp/api/docs/oauth/sign-in")
        assert resp.status_code == 400
        assert "Each person signs in" in resp.json()["message"]
        assert auth.codes == {}

    def test_rotating_the_key_reseals_every_sign_in(
        self, site: TestClient, auth: SyntheticAuthServer
    ) -> None:
        _, ada_guid = _signed_in(site, auth, "ada@example.com")
        before = _tokens(site, ada_guid).key_id
        root, _ = _person(site, "root@example.com", ADMINISTRATOR)
        resp = root.post("/settings/mcp/api/token-key/rotate")
        assert resp.status_code == 200, resp.text
        assert resp.json()["resealed"] == 1
        after = _tokens(site, ada_guid).key_id
        assert after != before

    def test_a_deactivated_person_is_swept(
        self, site: TestClient, auth: SyntheticAuthServer
    ) -> None:
        from warden.identity.users import UserStatus

        _, ada_guid = _signed_in(site, auth, "ada@example.com")
        _, bob_guid = _signed_in(site, auth, "bob@example.com")
        identity = runtime(site).identity

        async def deactivate() -> None:
            user = await identity.users.get_by_email("ada@example.com")
            await identity.users.set_status(user.id, UserStatus.DEACTIVATED, actor="test")

        site.portal.call(deactivate)  # type: ignore[attr-defined]
        manager: MCPManager = site.app.state.mcp_manager  # type: ignore[attr-defined]

        async def sweep() -> list[tuple[str, str, str]]:
            return await manager.sweep()

        removed = site.portal.call(sweep)  # type: ignore[attr-defined]
        assert removed == [("docs", ada_guid, "user_inactive")]
        assert _tokens(site, ada_guid) is None and _tokens(site, bob_guid) is not None

    def test_a_lost_grant_is_swept(self, site: TestClient, auth: SyntheticAuthServer) -> None:
        _, ada_guid = _signed_in(site, auth, "ada@example.com")
        source: Any = site.app.state.instance_settings  # type: ignore[attr-defined]

        async def regrant() -> list[tuple[str, str, str]]:
            await source.set(
                "mcp.servers",
                [{**SERVERS[0], "roles": [AUDITOR]}, SERVERS[1]],
                actor="test",
            )
            return await site.app.state.mcp_manager.sweep()  # type: ignore[attr-defined,no-any-return]

        removed = site.portal.call(regrant)  # type: ignore[attr-defined]
        assert removed == [("docs", ada_guid, "grant_removed")]


class TestTwoReplicas:
    def test_a_callback_on_another_replica_completes_where_it_started(
        self,
        config: Path,
        server_db: DatabaseSettings,
        auth: SyntheticAuthServer,
    ) -> None:
        with ExitStack() as stack:
            one = stack.enter_context(server_client(config, server_db))
            _install(one, auth)
            two = stack.enter_context(server_client(config, server_db))
            _install(two, auth)

            ada, guid = _person(one, "ada@example.com", USER)
            url, cookies = _start(ada, auth)
            elsewhere = TestClient(two.app, base_url=PUBLIC)
            elsewhere.portal = two.portal  # type: ignore[attr-defined]
            for name, value in cookies.items():
                elsewhere.cookies.set(name, value, path=oauth.CALLBACK_PATH)
            resp = _callback(elsewhere, url)
            assert resp.status_code == 200, resp.text
            assert _tokens(one, guid) is not None
            pending = _db(one).call(
                repo.get_pending, oauth.binding_of(next(iter(cookies.values())))
            )
            assert pending is None  # used once, then removed

    def test_a_handed_on_callback_is_used_once(
        self,
        config: Path,
        server_db: DatabaseSettings,
        auth: SyntheticAuthServer,
    ) -> None:
        with ExitStack() as stack:
            one = stack.enter_context(server_client(config, server_db))
            _install(one, auth)
            two = stack.enter_context(server_client(config, server_db))
            _install(two, auth)

            ada, _ = _person(one, "ada@example.com", USER)
            url, cookies = _start(ada, auth)
            elsewhere = TestClient(two.app, base_url=PUBLIC)
            elsewhere.portal = two.portal  # type: ignore[attr-defined]
            for name, value in cookies.items():
                elsewhere.cookies.set(name, value, path=oauth.CALLBACK_PATH)
            assert _callback(elsewhere, url).status_code == 200
            assert _callback(elsewhere, url).status_code == 400


def test_the_relay_message_carries_no_callback_in_clear() -> None:
    """What travels between replicas is sealed for the binding (see the relay)."""
    from spark.mcp_integration.token_crypto import TokenKeys
    from tests.mcp_oauth_helpers import MemorySecrets

    keys = TokenKeys(MemorySecrets())
    url = "https://spark.example.com/mcp/oauth/callback?code=code-dev-only&state=s"
    sealed = keys.seal_text("b" * 64, url)
    assert "code-dev-only" not in sealed and "code-dev-only" not in json.dumps(sealed)
    assert keys.open_text("b" * 64, sealed) == url


def test_a_lapsed_sign_in_is_not_handed_on(
    config: Path, server_db: DatabaseSettings, auth: SyntheticAuthServer  # noqa: F811
) -> None:
    with ExitStack() as stack:
        one = stack.enter_context(server_client(config, server_db))
        _install(one, auth)
        two = stack.enter_context(server_client(config, server_db))
        _install(two, auth)
        ada, guid = _person(one, "ada@example.com", USER)
        url, cookies = _start(ada, auth)
        _db(one).call(
            _execute, "UPDATE mcp_sign_ins SET expires_at = '2000-01-01T00:00:00.000000+00:00'"
        )
        elsewhere = TestClient(two.app, base_url=PUBLIC)
        elsewhere.portal = two.portal  # type: ignore[attr-defined]
        for name, value in cookies.items():
            elsewhere.cookies.set(name, value, path=oauth.CALLBACK_PATH)
        assert _callback(elsewhere, url).status_code == 400
        assert _tokens(one, guid) is None


async def _execute(db: Any, sql: str) -> None:
    await db.execute(sql)
