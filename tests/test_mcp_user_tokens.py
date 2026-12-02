"""conduit's token store for one person's sign-in to a per-user MCP server.

Run against conduit's real OAuth client and the synthetic authorisation server, on
SQLite and PostgreSQL. Guards under test: each person's sign-in lands in their own
row and only they read it; the dynamic registration stays one per server; a row
moved to another user does not open and is removed; a refresh is made once when
two replicas and the worker want it at the same moment, and every one of them ends
with the new tokens; a sign-out during a refresh is not undone; rekeying reseals
every row and retires the old key.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from conduit.core.backends import TokenSet
from conduit.mcp import McpAuthError, SignInRequest, SignInResult
from pydantic import SecretStr

from spark.database import mcp_tokens as repo
from spark.mcp_integration import oauth
from spark.mcp_integration.client import MCPClient, MCPServerConfig, conduit_name
from spark.mcp_integration.token_crypto import TokenKeys
from spark.mcp_integration.user_tokens import (
    UserStores,
    UserTokenStore,
    database_runner,
    rekey,
)
from tests.mcp_oauth_helpers import MemorySecrets, SyntheticAuthServer

pytestmark = pytest.mark.asyncio

URL = "https://mcp.example.com/mcp"
REDIRECT = "https://spark.example.com/mcp/oauth/callback"
CONFIG = MCPServerConfig(
    name="docs", transport="http", url=URL, auth_type="oauth", sign_in_mode="per_user"
)
TOKEN_KEY = f"mcp:{conduit_name('docs')}"


class Browser:
    """conduit's sign-in hook, played by the test as the person's browser."""

    redirect_uri = REDIRECT

    def __init__(self, auth: SyntheticAuthServer) -> None:
        self._auth = auth

    async def sign_in(self, request: SignInRequest) -> SignInResult:
        return SignInResult(callback_url=self._auth.authorise(request.authorization_url))


class Deployment:
    """One database and one secrets store, shared by every 'process' a test makes."""

    def __init__(self, db: Any) -> None:
        self.db = db
        self.secrets = MemorySecrets()
        self.auth = SyntheticAuthServer(URL)

    def stores(self, holder: str, **options: Any) -> UserStores:
        """A process's stores: its own key cache and refresh-lease holder."""
        return UserStores(
            run=database_runner(self.db),
            keys=TokenKeys(self.secrets),
            registration=lambda server: oauth.token_store(self.secrets, server),
            holder=holder,
            **options,
        )

    def oauth(self, store: UserTokenStore, *, sign_in: bool = False) -> Any:
        client = MCPClient(CONFIG, tokens=store, http_transport=self.auth.transport())
        return client.oauth_client(Browser(self.auth) if sign_in else None)


@pytest.fixture
def deployment(spark_db: Any) -> Deployment:
    return Deployment(spark_db)


async def _sign_in(dep: Deployment, stores: UserStores, user: str) -> str:
    token = await dep.oauth(stores.store("docs", user), sign_in=True).access_token()
    return str(token.get_secret_value())


class TestPerPerson:
    async def test_each_person_has_their_own_tokens(self, deployment: Deployment) -> None:
        stores = deployment.stores("r1")
        ada = await _sign_in(deployment, stores, "ada")
        bob = await _sign_in(deployment, stores, "bob")
        assert ada != bob
        again = await deployment.oauth(stores.store("docs", "ada")).access_token(interactive=False)
        assert again.get_secret_value() == ada
        assert await repo.get_tokens(deployment.db, "cy", "docs") is None
        with pytest.raises(McpAuthError):
            await deployment.oauth(stores.store("docs", "cy")).access_token(interactive=False)

    async def test_no_token_in_the_database_or_the_secrets_store(
        self, deployment: Deployment
    ) -> None:
        stores = deployment.stores("r1")
        await _sign_in(deployment, stores, "ada")
        row = await repo.get_tokens(deployment.db, "ada", "docs")
        assert row is not None
        stored = " ".join(str(v) for v in vars(row).values())
        for value in deployment.auth.issued:
            if value.startswith(("access", "refresh")):
                assert value not in stored
                assert all(value not in v for v in deployment.secrets.data.values())

    async def test_the_registration_is_one_per_server(self, deployment: Deployment) -> None:
        stores = deployment.stores("r1")
        for user in ("ada", "bob", "cy"):
            await _sign_in(deployment, stores, user)
        assert len(deployment.auth.clients) == 1
        assert oauth.token_store(deployment.secrets, "docs").signed_in() is False

    async def test_a_row_moved_to_another_user_does_not_open(self, deployment: Deployment) -> None:
        stores = deployment.stores("r1")
        await _sign_in(deployment, stores, "ada")
        await deployment.db.execute(
            "UPDATE mcp_user_tokens SET user_guid = 'mallory' WHERE user_guid = 'ada'"
        )
        moved = deployment.stores("r2").store("docs", "mallory")
        assert await moved.get(TOKEN_KEY) is None
        assert await repo.get_tokens(deployment.db, "mallory", "docs") is None

    async def test_without_the_key_the_row_does_not_open(self, deployment: Deployment) -> None:
        stores = deployment.stores("r1")
        await _sign_in(deployment, stores, "ada")
        for name in [n for n in deployment.secrets.data if n.startswith("mcp_token_key_")]:
            del deployment.secrets.data[name]
        assert await deployment.stores("r2").store("docs", "ada").get(TOKEN_KEY) is None


class TestRefreshRace:
    async def test_two_replicas_and_the_worker_refresh_once(self, deployment: Deployment) -> None:
        deployment.auth.expires_in = 30  # inside conduit's 60 s margin: due at once
        await _sign_in(deployment, deployment.stores("r1"), "ada")
        deployment.auth.expires_in = 3600
        processes = [deployment.stores(h) for h in ("replica-1", "replica-2", "worker")]
        clients = [deployment.oauth(p.store("docs", "ada")) for p in processes]
        tokens = await asyncio.gather(*(c.access_token(interactive=False) for c in clients))
        assert deployment.auth.refreshes == 1
        assert len({t.get_secret_value() for t in tokens}) == 1
        row = await repo.get_tokens(deployment.db, "ada", "docs")
        assert row is not None and row.refresh_lease_holder is None
        # The stored refresh token is the live one: a later refresh still works.
        stored = await processes[0].store("docs", "ada").get(TOKEN_KEY)
        assert stored is not None and stored.refresh_token is not None
        assert stored.refresh_token.get_secret_value() in deployment.auth.refresh_tokens

    async def test_a_lapsed_lease_is_taken_over(self, deployment: Deployment) -> None:
        deployment.auth.expires_in = 30
        await _sign_in(deployment, deployment.stores("r1"), "ada")
        deployment.auth.expires_in = 3600
        row = await repo.get_tokens(deployment.db, "ada", "docs")
        assert row is not None
        past = datetime.now(UTC) - timedelta(seconds=1)
        await repo.take_lease(
            deployment.db,
            "ada",
            "docs",
            version=row.version,
            holder="gone",
            until=repo.stamp(past),
            now=repo.stamp(past - timedelta(seconds=30)),
        )
        process = deployment.stores("r2", wait_seconds=5)
        token = await deployment.oauth(process.store("docs", "ada")).access_token(interactive=False)
        assert token.get_secret_value() and deployment.auth.refreshes == 1

    async def test_a_sign_out_during_a_refresh_is_not_undone(self, deployment: Deployment) -> None:
        deployment.auth.expires_in = 30
        await _sign_in(deployment, deployment.stores("r1"), "ada")
        store = deployment.stores("r2").store("docs", "ada")
        assert await store.get(TOKEN_KEY) is not None  # reads version n, takes the lease
        await repo.delete_tokens(deployment.db, "ada", "docs")  # signed out meanwhile
        await store.put(
            TOKEN_KEY,
            TokenSet(access_token=SecretStr("access-late-dev-only"), refresh_token=None),
        )
        assert await repo.get_tokens(deployment.db, "ada", "docs") is None

    async def test_a_refused_refresh_drops_only_that_persons_tokens(
        self, deployment: Deployment
    ) -> None:
        deployment.auth.expires_in = 30
        stores = deployment.stores("r1")
        await _sign_in(deployment, stores, "ada")
        await _sign_in(deployment, stores, "bob")
        deployment.auth.refresh_tokens.clear()  # the authorisation server forgets them
        with pytest.raises(McpAuthError):
            await deployment.oauth(stores.store("docs", "ada")).access_token(interactive=False)
        assert await repo.get_tokens(deployment.db, "ada", "docs") is None
        assert await repo.get_tokens(deployment.db, "bob", "docs") is not None


class TestRekey:
    async def test_rekey_reseals_and_retires(self, deployment: Deployment) -> None:
        stores = deployment.stores("r1")
        await _sign_in(deployment, stores, "ada")
        await _sign_in(deployment, stores, "bob")
        old = deployment.secrets.data["mcp_token_key_current"]
        new = stores.keys.rotate()
        counts = await rekey(stores.run, stores.keys)
        assert counts == {"resealed": 2, "skipped": 0, "retired": 1}
        assert await repo.key_ids(deployment.db) == {new}
        assert f"mcp_token_key_{old}" not in deployment.secrets.data
        fresh = deployment.stores("r2")
        assert await fresh.store("docs", "ada").get(TOKEN_KEY) is not None


async def test_repr_names_no_token() -> None:
    store = UserTokenStore(
        "docs",
        "ada",
        run=None,  # type: ignore[arg-type]
        keys=TokenKeys(MemorySecrets()),
        registration=None,
        holder="r1",
    )
    assert repr(store) == "UserTokenStore('docs', 'ada')"
