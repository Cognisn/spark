"""MCP server management: connection, tool discovery, and execution.

Each server is reached through conduit's MCP client over the official SDK
(:class:`~spark.mcp_integration.client.MCPClient`), on the process's conduit loop
(:meth:`MCPManager.bind`). SPARK keeps its policy above conduit (M2): which
servers a caller may use (asked of :mod:`spark.tools.registry`), the audit of
every call, and the untrusted-content handling of every result (A16, in the
conversation manager).

Personal mode offers every connected server to its single user, as before.

Server mode (A12) offers a caller only the servers its permissions grant
(``spark.mcp.<server>``, see :mod:`spark.mcp_integration.servers`):
:meth:`MCPManager.list_all_tools` and :meth:`MCPManager.call_tool` take the
caller's ``permissions``, and without them list nothing and refuse every call
(fail closed). Every tool call, in either mode, is reported to SPARK's audit
trail (:mod:`spark.identity.audit`, a no-op in personal mode) with the user,
conversation, server, tool and outcome, including failures and refusals; the
arguments and the result are never recorded.

**Sign-in modes (server mode).** An OAuth server is ``shared`` (one sign-in for the
instance, one connection per process, as before) or ``per_user``
(:attr:`MCPServerConfig.sign_in_mode`): each person granted it signs in as
themselves (:meth:`MCPManager.start_user_sign_in`) and their calls go through a
connection of their own, made with their own tokens
(:mod:`spark.mcp_integration.user_tokens`). The caller's connection is chosen by
the ``user_guid`` every call already carries; a per-user server called without
one is refused (fail closed). A person's connection opens at first use, closes
after :data:`IDLE_SECONDS` unused, and a replica keeps at most
:data:`MAX_USER_CONNECTIONS` (the least recently used idle one is closed to make
room). The tool list of a per-user server is listed once, through the first
connection that opens on the replica, and shared: the tools a person may call are
still decided by their grant, and the server decides what their own tokens allow.
A call by someone not signed in, or whose sign-in has expired, answers a
structured ``signInRequired`` result and plain words for the model
(:func:`spark.mcp_integration.status.model_text`) instead of failing.

**Reconnection (both modes).** A connection that is lost, does not open, or whose
tokens cannot be refreshed for a reason that may pass is tried again with backoff
(:func:`spark.mcp_integration.status.backoff`) for up to half an hour, then left
``failed`` until its next use or settings change. Tokens that were refused go
straight to ``sign_in_expired``. Each connection's state
(:class:`spark.mcp_integration.status.Link`) is what the status routes show, and
a loss, a restoration and giving up are audited.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from collections.abc import Callable, Coroutine, Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final, Protocol, TypeVar

from spark.mcp_integration.client import MCPClient, MCPServerConfig, StdioRefused
from spark.mcp_integration.oauth import (
    SecretsLike,
    SecretsTokenStore,
    SignIns,
    token_store,
)
from spark.mcp_integration.status import (
    GIVE_UP_SECONDS,
    SIGN_IN_FAILURES,
    SIGN_IN_STATES,
    Link,
    backoff,
    model_text,
    state_text,
)

if TYPE_CHECKING:
    from conduit import SecretResolver

    from spark.mcp_integration.oauth import SignInStarted
    from spark.mcp_integration.user_tokens import UserStores, UserTokenStore

logger = logging.getLogger(__name__)

__all__ = [
    "UNSCOPED",
    "MCPClient",
    "MCPManager",
    "MCPServerConfig",
    "MCPToolRefused",
    "RefreshResult",
    "StdioRefused",
    "identity_changed",
    "is_per_user",
    "run_on",
    "unavailable_result",
]

T = TypeVar("T")

#: Seconds a refresh waits for one server to list its tools.
REFRESH_TIMEOUT: float = 5.0
#: Per-user connections a replica keeps open at most.
MAX_USER_CONNECTIONS: Final = 64
#: Seconds a per-user connection stays open unused.
IDLE_SECONDS: Final = 600.0
#: Seconds between the manager's checks (lost connections, idle ones, the sweep).
MAINTENANCE_SECONDS: float = 30.0
#: Seconds between cleanup sweeps of per-user tokens.
SWEEP_SECONDS: Final = 3600.0
#: Seconds before a per-user server without a tool list is tried again.
_DISCOVERY_RETRY: Final = 60.0
#: The configuration fields whose change means tokens were issued for something else.
OAUTH_IDENTITY: Final = (
    "url",
    "transport",
    "auth_type",
    "oauth_client_id",
    "oauth_issuer",
)


@dataclass
class RefreshResult:
    """The outcome of refreshing one server's tools.

    ``tools`` is the server's list after the refresh (the old list when ``error`` is
    set); ``added``, ``removed`` and ``changed`` name tools whose presence, description
    or input schema differ from the list before.
    """

    server: str
    tools: list[dict[str, Any]] = field(default_factory=list)
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    error: str | None = None


class MCPToolRefused(PermissionError):
    """The caller may not use this MCP server (server mode)."""


class _Unscoped:
    """No permissions were given: personal mode offers everything, a server nothing."""

    def __repr__(self) -> str:
        return "UNSCOPED"


UNSCOPED: Final = _Unscoped()

Scope = Iterable[str] | None | _Unscoped


class ClientLike(Protocol):
    """What the manager needs of a client (:class:`MCPClient`, or a test's fake)."""

    @property
    def name(self) -> str: ...

    @property
    def connected(self) -> bool: ...

    @property
    def config(self) -> MCPServerConfig: ...

    async def connect(self) -> bool: ...

    async def disconnect(self) -> None: ...

    async def list_tools(self) -> list[dict[str, Any]]: ...

    async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]: ...


def _usable(client: ClientLike) -> bool:
    """Whether ``client`` can take a listing or a call: connected, or its session lost.

    A lost session (:attr:`MCPClient.lost`) is re-opened by the client itself, for
    the same server with the same credentials; a test's fake has no ``lost``.
    """
    return client.connected or bool(getattr(client, "lost", False))


async def run_on(loop: asyncio.AbstractEventLoop | None, coro: Coroutine[Any, Any, T]) -> T:
    """Await ``coro`` on ``loop`` (conduit's), from whichever loop the caller is on.

    An MCP session belongs to the loop it was opened on, so every session lives
    on the process's conduit loop; a caller on another loop (a request handler)
    has its work carried there and awaits the result.
    """
    if loop is None or loop.is_closed():
        return await coro
    try:
        current: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
    except RuntimeError:  # pragma: no cover - always awaited inside a loop
        current = None
    if current is loop:
        return await coro
    return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(coro, loop))


def _konfig_store(resolver: Any) -> SecretsLike | None:
    """The konfig secrets store behind conduit's konfig resolver, if ``resolver`` is one.

    Start-up gives the manager only the resolver; its store also holds the OAuth
    tokens, so the manager reads it from there.
    """
    try:
        from conduit.integrations.konfig import KonfigSecretResolver
    except ImportError:  # pragma: no cover - conduit ships the konfig integration
        return None
    if not isinstance(resolver, KonfigSecretResolver):
        return None
    store = getattr(resolver, "_secrets", None)
    if store is None or not all(
        callable(getattr(store, m, None)) for m in ("get", "set", "delete")
    ):
        return None
    return store  # type: ignore[no-any-return]


def _server_mode() -> bool:
    from spark import mode

    try:
        return mode.is_server()
    except RuntimeError:
        # A process that never configured its mode (a test, a script) is personal.
        return False


def is_per_user(config: MCPServerConfig) -> bool:
    """Whether ``config`` is a per-user server here (server mode, OAuth, ``per_user``)."""
    return (
        config.sign_in_mode == "per_user"
        and config.auth_type == "oauth"
        and config.transport != "stdio"
        and _server_mode()
    )


def identity_changed(before: MCPServerConfig, after: MCPServerConfig | None) -> bool:
    """Whether tokens issued for ``before`` no longer belong to ``after``."""
    if after is None:
        return True
    return any(getattr(before, f) != getattr(after, f) for f in OAUTH_IDENTITY)


def _audit(
    refused: bool,
    result: str,
    *,
    server: str | None,
    tool: str,
    user_guid: str | None,
    conversation_id: Any,
) -> None:
    """Report one tool call (never its arguments or result); a no-op in personal mode."""
    from spark.identity import audit

    audit.submit(
        audit.MCP_TOOL_REFUSED if refused else audit.MCP_TOOL_CALLED,
        "success" if result == "success" else "failure",
        user_guid=user_guid,
        resource_type="mcp_tool",
        resource_id=f"{server}/{tool}" if server else tool,
        details={
            "server": server,
            "tool": tool,
            "conversation_id": conversation_id,
            "result": result,
        },
    )


def _audit_connection(action: str, server: str, user_guid: str | None, **details: Any) -> None:
    """Report a connection lost, restored or given up (never a token)."""
    from spark.identity import audit

    audit.submit(
        action,
        "success" if action == audit.MCP_CONNECTION_RESTORED else "failure",
        user_guid=user_guid,
        resource_type="mcp_server",
        resource_id=server,
        details={"server": server, "user_guid": user_guid, **details},
    )


def _audit_revoked(server: str, user_guid: str, reason: str, *, actor: str) -> None:
    from spark.identity import audit

    audit.submit(
        audit.MCP_OAUTH_USER_REVOKED,
        "success",
        user_guid=user_guid,
        resource_type="mcp_server",
        resource_id=server,
        details={
            "server": server,
            "user_guid": user_guid,
            "reason": reason,
            "by": actor,
        },
    )


def unavailable_result(server: str, state: str, *, per_user: bool) -> dict[str, Any]:
    """A tool result saying why ``server`` cannot take the call, for the model and the page.

    A sign-in state of a per-user server carries ``signInRequired`` (``server``,
    ``status``) for the page's sign-in card.
    """
    result: dict[str, Any] = {
        "content": [{"type": "text", "text": model_text(server, state, per_user=per_user)}],
        "isError": True,
        "mcpStatus": {"server": server, "status": state},
    }
    if state in SIGN_IN_STATES and per_user:
        result["signInRequired"] = {"server": server, "status": state}
    return result


_Key = tuple[str, str]  # (server, user guid); "" for a shared server's connection


class MCPManager:
    """Manages multiple MCP server connections.

    Its sessions live on one loop, the process's conduit loop (:meth:`bind`, done by
    :class:`~spark.mcp_integration.runtime.MCPRuntime`): every coroutine method may
    be awaited from any loop and runs there. ``secrets`` is SPARK's resolver over
    konfig, given to each client for credentials configured as references.

    ``tokens`` is konfig's secrets store, which holds each shared OAuth server's
    tokens (:mod:`spark.mcp_integration.oauth`) and the data key of the per-user
    ones; without it, the store behind a konfig ``secrets`` resolver is used.
    :attr:`sign_ins` holds the pending OAuth sign-ins.

    ``user_client_factory`` makes one person's client of a per-user server with
    their token store (tests replace the network through it). ``reconnect`` turns
    the background reconnection off. ``discover_with_others`` lets a per-user
    server's tool list be listed through any signed-in person's connection when
    none is open on this replica; an action's manager turns it off, so a run sees
    only what its owner's own sign-in lists.
    """

    def __init__(
        self,
        client_factory: Callable[[MCPServerConfig], ClientLike] | None = None,
        *,
        secrets: SecretResolver | None = None,
        tokens: SecretsLike | None = None,
        user_client_factory: Callable[[MCPServerConfig, Any], ClientLike] | None = None,
        reconnect: bool = True,
        discover_with_others: bool = True,
        max_user_connections: int = MAX_USER_CONNECTIONS,
        idle_seconds: float = IDLE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._secrets = secrets
        self._token_secrets: SecretsLike | None = (
            tokens if tokens is not None else _konfig_store(secrets)
        )
        self.sign_ins = SignIns()
        self._client_factory: Callable[[MCPServerConfig], ClientLike] = (
            client_factory if client_factory is not None else self._new_client
        )
        self._user_client_factory: Callable[[MCPServerConfig, Any], ClientLike] = (
            user_client_factory if user_client_factory is not None else self._new_user_client
        )
        self._clients: dict[str, ClientLike] = {}
        self._tools_cache: list[dict[str, Any]] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._reconnect = reconnect
        self._discover_with_others = discover_with_others
        self.max_user_connections = max_user_connections
        self.idle_seconds = idle_seconds
        self._clock = clock
        # Connection states: shared servers' by name, per-user ones by (server, user).
        self._links: dict[str, Link] = {}
        self._user_links: OrderedDict[_Key, Link] = OrderedDict()
        self._server_tools: dict[str, list[dict[str, Any]]] = {}
        self._discovery_tried: dict[str, float] = {}
        self._expired: set[_Key] = set()
        # Where per-user tokens live (server mode): the app's, or attached directly.
        self._app_state: Any = None
        self._database: Any = None
        self._key_secrets: SecretsLike | None = None
        self._users: UserStores | None = None
        self._maintenance: asyncio.Task[None] | None = None
        self._last_sweep = 0.0
        #: The cross-replica sign-in relay (:mod:`spark.mcp_integration.relay`), if any.
        self.relay: Any = None

    def _new_client(self, config: MCPServerConfig) -> ClientLike:
        return MCPClient(config, secrets=self._secrets, tokens=self.token_store(config.name))

    def _new_user_client(self, config: MCPServerConfig, store: Any) -> ClientLike:
        return MCPClient(config, secrets=self._secrets, tokens=store)

    def token_store(self, name: str) -> SecretsTokenStore | None:
        """The OAuth token store of server ``name`` (``None`` without a secrets store)."""
        if self._token_secrets is None:
            return None
        return token_store(self._token_secrets, name)

    @property
    def token_secrets(self) -> SecretsLike | None:
        """The secrets store holding the OAuth tokens."""
        return self._token_secrets

    def new_client(self, config: MCPServerConfig) -> ClientLike:
        """A client for ``config`` made as the manager makes its own (not registered)."""
        return self._client_factory(config)

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        """Keep every session on ``loop`` (conduit's), whoever awaits the manager."""
        self._loop = loop

    @property
    def loop(self) -> asyncio.AbstractEventLoop | None:
        """The loop the sessions live on, once bound."""
        return self._loop

    # -- Where per-user tokens live (server mode) -----------------------------------

    def attach_app(self, state: Any) -> None:
        """Read the database, the secrets store, warden and the settings from the app's
        ``state`` when first needed (per-user tokens, their cleanup, the relay)."""
        self._app_state = state

    @property
    def app_state(self) -> Any:
        return self._app_state

    def attach_database(self, database: Any, secrets: SecretsLike | None = None) -> None:
        """Keep per-user tokens in ``database`` (a process without an app: an action).

        ``secrets`` holds the data key (default: the manager's secrets store).
        """
        self._database = database
        self._key_secrets = secrets

    def database(self) -> Any:
        """The database holding per-user tokens, or ``None``."""
        if self._database is not None:
            return self._database
        return getattr(self._app_state, "database", None) if self._app_state is not None else None

    def user_stores(self) -> UserStores | None:
        """This process's per-user token stores (``None`` without a database)."""
        if self._users is not None:
            return self._users
        database = self.database()
        secrets = self._key_secrets
        if secrets is None and self._app_state is not None:
            secrets = getattr(getattr(self._app_state, "ctx", None), "secrets", None)
        secrets = secrets or self._token_secrets
        if database is None or secrets is None:
            return None
        from spark.mcp_integration.token_crypto import TokenKeys
        from spark.mcp_integration.user_tokens import UserStores, database_runner

        self._users = UserStores(
            run=database_runner(database),
            keys=TokenKeys(secrets),
            registration=self.token_store,
        )
        return self._users

    def user_store(self, name: str, user_guid: str) -> UserTokenStore | None:
        """``user_guid``'s token store for per-user server ``name``."""
        users = self.user_stores()
        return users.store(name, user_guid) if users is not None else None

    def per_user(self, name: str) -> bool:
        """Whether registered server ``name`` is a per-user server here."""
        client = self._clients.get(name)
        return client is not None and is_per_user(client.config)

    def add_server(self, config: MCPServerConfig) -> None:
        """Add an MCP server configuration."""
        if not config.enabled:
            logger.info("Skipping disabled MCP server: %s", config.name)
            return
        self._clients[config.name] = self._client_factory(config)
        self._tools_cache = None

    @property
    def servers(self) -> dict[str, ClientLike]:
        """All registered MCP clients (unfiltered: for administration, never for a user).

        A per-user server's client here is never connected: each person's is their own.
        """
        return dict(self._clients)

    # -- Scoping (server mode) -----------------------------------------------------

    def _granted(self, name: str, permissions: Scope) -> bool:
        """Whether a caller with ``permissions`` may use server ``name``.

        Asked of SPARK's tool decision point,
        :func:`spark.tools.registry.is_mcp_server_available`.
        """
        from spark.tools.registry import is_mcp_server_available

        return is_mcp_server_available(name, permissions=permissions)

    def servers_for(self, permissions: Scope = UNSCOPED) -> dict[str, ClientLike]:
        """The registered clients a caller with ``permissions`` may see."""
        return {n: c for n, c in self._clients.items() if self._granted(n, permissions)}

    def cached_tools(self, *, permissions: Scope = UNSCOPED) -> list[dict[str, Any]]:
        """The tools already discovered, as a caller with ``permissions`` may see them."""
        return [
            t for t in (self._tools_cache or []) if self._granted(str(t.get("server")), permissions)
        ]

    def tools_of(self, name: str, *, permissions: Scope = UNSCOPED) -> list[dict[str, Any]]:
        """Server ``name``'s tools as already listed, when ``permissions`` grant it.

        Nothing is listed now. A per-user server's tools are its shared list (listed
        through a signed-in person's connection), so someone not yet signed in still
        sees what they would get; a server not granted gives nothing.
        """
        if name not in self._clients or not self._granted(name, permissions):
            return []
        cached = [dict(t) for t in (self._tools_cache or []) if t.get("server") == name]
        if cached or not self.per_user(name):
            return cached
        return [dict(t, server=name) for t in self._server_tools.get(name, [])]

    # -- Connection states -----------------------------------------------------------

    def _link(self, name: str) -> Link:
        link = self._links.get(name)
        client = self._clients[name]
        if link is None or link.client is not client:
            if link is not None:
                link.stop()
            link = Link(client)
            self._links[name] = link
        return link

    def _owns(self, key: _Key, link: Link) -> bool:
        if key[1]:
            return self._user_links.get(key) is link
        return self._links.get(key[0]) is link

    def _can_retry(self) -> bool:
        if not self._reconnect or self._loop is None:
            return False
        try:
            return asyncio.get_running_loop() is self._loop
        except RuntimeError:
            return False

    async def _held(self, link: Link, key: _Key) -> bool:
        """Whether tokens were held before a connection (so a refusal means 'expired')."""
        if not getattr(link.client, "is_oauth", False):
            return False
        if key[1]:
            return await self._has_tokens(key[0], key[1])
        signed_in = getattr(getattr(link.client, "_tokens", None), "signed_in", None)
        if not callable(signed_in):
            return False
        return bool(await asyncio.to_thread(signed_in))

    async def _connect(self, key: _Key, link: Link) -> bool:
        """Open ``link``'s connection and record how it went (see the module)."""
        held = await self._held(link, key)
        restoring = link.lost or link.attempts > 0
        if await link.client.connect():
            await self._connected(key, link, restored=restoring)
            return True
        await self._failed(key, link, held=held)
        return False

    async def _connected(self, key: _Key, link: Link, *, restored: bool) -> None:
        from spark.identity import audit

        link.state = "connected"
        link.reason = None
        link.attempts = 0
        link.first_failure = None
        link.next_at = None
        link.lost = False
        if restored:
            logger.info("MCP server %s: connection restored", key[0])
            _audit_connection(audit.MCP_CONNECTION_RESTORED, key[0], key[1] or None)
        if key[1]:
            self._expired.discard(key)
            if key[0] not in self._server_tools:
                await self._list_user_tools(key[0], link)

    async def _list_user_tools(self, name: str, link: Link) -> None:
        try:
            tools = await asyncio.wait_for(link.client.list_tools(), timeout=REFRESH_TIMEOUT)
        except Exception as e:  # noqa: BLE001 - listed again at the next connection
            logger.warning("Failed to list tools from %s: %s", name, type(e).__name__)
            return
        self._server_tools[name] = [dict(t, server=name) for t in tools]
        self._tools_cache = None

    async def _release(self, link: Link) -> None:
        release = getattr(getattr(link.client, "_tokens", None), "release", None)
        if callable(release):
            try:
                await release()
            except Exception:  # noqa: BLE001 - the lease lapses by itself
                pass

    def _signed_out(self, key: _Key, link: Link, reason: str | None, *, held: bool) -> None:
        link.stop()
        link.reason = reason
        link.state = "sign_in_expired" if held else "not_signed_in"
        link.next_at = None
        if key[1] and held:
            self._expired.add(key)

    async def _failed(self, key: _Key, link: Link, *, held: bool) -> None:
        await self._release(link)
        reason = getattr(link.client, "last_failure", None)
        if reason in SIGN_IN_FAILURES:
            self._signed_out(key, link, reason, held=held)
            return
        link.reason = reason
        if link.first_failure is None:
            link.first_failure = self._clock()
        self._schedule(key, link)

    def _schedule(self, key: _Key, link: Link) -> None:
        if link.task is not None and not link.task.done():
            link.state = "reconnecting"
            return
        if not self._can_retry():
            link.state = "failed"
            return
        link.state = "reconnecting"
        link.task = asyncio.get_running_loop().create_task(
            self._retry(key, link), name=f"spark-mcp-reconnect-{key[0]}"
        )

    async def _retry(self, key: _Key, link: Link) -> None:
        from spark.identity import audit

        try:
            while self._owns(key, link):
                link.attempts += 1
                delay = backoff(link.attempts)
                now = self._clock()
                first = link.first_failure if link.first_failure is not None else now
                if now + delay - first > GIVE_UP_SECONDS:
                    link.state = "failed"
                    link.next_at = None
                    logger.warning(
                        "MCP server %s: not reconnected after %d attempts; trying again at "
                        "its next use",
                        key[0],
                        link.attempts - 1,
                    )
                    _audit_connection(
                        audit.MCP_CONNECTION_FAILED,
                        key[0],
                        key[1] or None,
                        reason=link.reason,
                    )
                    return
                link.next_at = now + delay
                await asyncio.sleep(delay)
                if not self._owns(key, link):
                    return
                held = await self._held(link, key)
                if await link.client.connect():
                    await self._connected(key, link, restored=True)
                    if not key[1]:
                        self._tools_cache = None
                        await self._discover()
                    return
                await self._release(link)
                reason = getattr(link.client, "last_failure", None)
                if reason in SIGN_IN_FAILURES:
                    link.task = None
                    self._signed_out(key, link, reason, held=held)
                    return
                link.reason = reason
        finally:
            if link.task is asyncio.current_task():
                link.task = None

    def _note_lost(self, key: _Key, link: Link) -> None:
        """``link``'s connection was found gone: reconnect it in the background."""
        from spark.identity import audit

        if link.state != "connected":
            return
        link.lost = True
        link.first_failure = self._clock()
        logger.warning("MCP server %s: connection lost; reconnecting", key[0])
        _audit_connection(audit.MCP_CONNECTION_LOST, key[0], key[1] or None)
        self._schedule(key, link)

    def _kick(self, key: _Key, link: Link) -> None:
        """A use found ``link`` given up: try again now (with backoff from the start)."""
        if link.state == "failed" and (link.task is None or link.task.done()):
            link.attempts = 0
            link.first_failure = self._clock()
            self._schedule(key, link)

    def server_status(self, name: str) -> dict[str, Any]:
        """A shared server's connection state for its administrator (no token)."""
        client = self._clients.get(name)
        if client is None:
            return Link(None, state="failed", reason="not_connected").as_dict(self._clock())
        link = self._links.get(name)
        if link is None:
            state = "connected" if _usable(client) else "connecting"
            return Link(client, state=state).as_dict(self._clock())
        shown = link.as_dict(self._clock())
        if link.state == "connected" and not client.connected and getattr(client, "lost", False):
            shown["state"] = "reconnecting"
            shown["message"] = state_text("reconnecting")
        return shown

    def _ensure_maintenance(self) -> None:
        if self._maintenance is not None and not self._maintenance.done():
            return
        if not self._can_retry():
            return
        self._maintenance = asyncio.get_running_loop().create_task(
            self._maintain(), name="spark-mcp-maintenance"
        )

    async def _maintain(self) -> None:
        while True:
            await asyncio.sleep(MAINTENANCE_SECONDS)
            try:
                await self.maintain_once()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - the next round tries again
                logger.warning("MCP maintenance failed: %s", type(e).__name__)

    async def maintain_once(self) -> None:
        """Reconnect lost shared connections, close idle per-user ones, sweep hourly."""
        for name, link in list(self._links.items()):
            client = link.client
            if (
                link.state == "connected"
                and not client.connected
                and getattr(client, "lost", False)
            ):
                self._note_lost((name, ""), link)
        now = self._clock()
        for key, link in list(self._user_links.items()):
            if link.in_use == 0 and now - link.last_used > self.idle_seconds:
                await self._close_user(key)
        if self._app_state is not None and now - self._last_sweep >= SWEEP_SECONDS:
            self._last_sweep = now
            await self._sweep()

    # -- Connections -----------------------------------------------------------------

    async def connect_all(
        self, *, progress_callback: Callable[[str, bool], Any] | None = None
    ) -> dict[str, bool]:
        """Connect to all registered shared servers. Returns name→success mapping.

        A server that cannot be reached is reported as ``False`` and the others still
        connect; it is tried again with backoff (see the module). A per-user server is
        not connected here (each person's connection opens at their first use) and is
        not in the mapping.
        """
        return await run_on(self._loop, self._connect_all(progress_callback))

    async def _connect_all(
        self, progress_callback: Callable[[str, bool], Any] | None
    ) -> dict[str, bool]:
        results: dict[str, bool] = {}
        for name, client in list(self._clients.items()):
            if is_per_user(client.config):
                continue
            success = await self._connect((name, ""), self._link(name))
            results[name] = success
            if progress_callback:
                progress_callback(name, success)
        self._tools_cache = None
        self._ensure_maintenance()
        return results

    async def disconnect_all(self) -> None:
        """Disconnect from all servers."""
        await run_on(self._loop, self._disconnect_all())

    async def _disconnect_all(self) -> None:
        task, self._maintenance = self._maintenance, None
        if task is not None and not task.done():
            task.cancel()
        for link in self._links.values():
            link.stop()
        for key in list(self._user_links):
            await self._close_user(key)
        for client in self._clients.values():
            await client.disconnect()
        self._tools_cache = None
        relay = self.relay
        if relay is not None:
            await relay.close()

    async def reconcile(self, configs: Iterable[MCPServerConfig]) -> set[str]:
        """Make the registered servers match ``configs``; returns the names that changed.

        A new or changed server is (re)connected, a removed or disabled one
        disconnected; unchanged servers keep their connection. The tool cache is
        rebuilt. A per-user server that was removed, switched to a shared sign-in or
        now names another address, client or issuer loses every person's tokens.
        """
        return await run_on(self._loop, self._reconcile(list(configs)))

    async def _reconcile(self, configs: list[MCPServerConfig]) -> set[str]:
        wanted = {c.name: c for c in configs if c.enabled}
        changed: set[str] = set()
        for name in [n for n in self._clients if n not in wanted]:
            await self._retire_tokens(self._clients[name].config, None)
            await self._drop(name)
            changed.add(name)
        for name, config in wanted.items():
            current = self._clients.get(name)
            if current is not None and current.config == config:
                continue
            if current is not None:
                await self._retire_tokens(current.config, config)
                await self._drop(name)
            self.add_server(config)
            changed.add(name)
            if is_per_user(config):
                continue
            if not await self._connect((name, ""), self._link(name)):
                logger.warning("MCP server %s did not connect after a settings change", name)
        self._tools_cache = None
        await self._discover()
        if changed:
            logger.info("MCP servers reconnected after a settings change: %s", sorted(changed))
        self._ensure_maintenance()
        return changed

    async def _retire_tokens(self, before: MCPServerConfig, after: MCPServerConfig | None) -> None:
        """Drop every person's tokens of ``before`` when ``after`` no longer uses them."""
        if not is_per_user(before):
            return
        if after is not None and is_per_user(after) and not identity_changed(before, after):
            return
        reason = "server_removed" if after is None else "server_changed"
        try:
            await self._remove_server_tokens(before, reason=reason)
        except Exception as e:  # noqa: BLE001 - the sweep removes them later
            logger.warning(
                "MCP server %s: per-user tokens not removed (%s)",
                before.name,
                type(e).__name__,
            )

    async def _drop(self, name: str) -> None:
        client = self._clients.pop(name)
        link = self._links.pop(name, None)
        if link is not None:
            link.stop()
        for key in [k for k in self._user_links if k[0] == name]:
            await self._close_user(key)
        self._server_tools.pop(name, None)
        self._discovery_tried.pop(name, None)
        if self._users is not None:
            self._users.drop(name)
        try:
            await client.disconnect()
        except Exception as e:  # noqa: BLE001 - a dead server must not stop the others
            logger.warning("Failed to disconnect MCP server %s: %s", name, e)

    # -- Per-user connections ----------------------------------------------------------

    async def _close_user(self, key: _Key) -> None:
        link = self._user_links.pop(key, None)
        if link is None:
            return
        link.stop()
        try:
            await link.client.disconnect()
        except Exception as e:  # noqa: BLE001 - closing regardless
            logger.warning("Failed to disconnect MCP server %s: %s", key[0], type(e).__name__)

    async def _make_room(self) -> bool:
        if len(self._user_links) < self.max_user_connections:
            return True
        for key, link in list(self._user_links.items()):  # least recently used first
            if link.in_use == 0:
                await self._close_user(key)
                return True
        return False

    async def _has_tokens(self, name: str, user_guid: str) -> bool:
        users = self.user_stores()
        if users is None:
            return False
        from spark.database import mcp_tokens as repo

        return await users.run(repo.get_tokens, user_guid, name) is not None

    async def _user_link(
        self, name: str, user_guid: str, *, open_: bool
    ) -> tuple[Link | None, str]:
        """``user_guid``'s connection to per-user server ``name`` and its state.

        With ``open_`` a connection is made when the person holds tokens; without, the
        state is only looked up (``signed_in`` when tokens are held but nothing is open).
        """
        key = (name, user_guid)
        link = self._user_links.get(key)
        if link is not None and link.state == "connected" and _usable(link.client):
            self._user_links.move_to_end(key)
            return link, "connected"
        if link is not None and link.state == "reconnecting":
            return link, "reconnecting"
        if self.user_store(name, user_guid) is None:
            return None, "failed"
        if not await self._has_tokens(name, user_guid):
            if link is not None:
                await self._close_user(key)
            return None, "sign_in_expired" if key in self._expired else "not_signed_in"
        if not open_:
            if link is not None and link.state == "failed":
                return link, "failed"
            return link, "signed_in"
        client = self._clients.get(name)
        store = self.user_store(name, user_guid)
        if client is None or store is None:
            return None, "failed"
        if link is None:
            if not await self._make_room():
                return None, "busy"
            link = Link(self._user_client_factory(client.config, store))
            self._user_links[key] = link
        link.last_used = self._clock()
        await self._connect(key, link)
        self._ensure_maintenance()
        state = link.state
        if state in SIGN_IN_STATES:
            await self._close_user(key)
        return link, state

    async def connect_user(self, name: str, user_guid: str) -> str:
        """Open ``user_guid``'s connection to per-user server ``name``; its state."""
        return await run_on(self._loop, self._connect_user(name, user_guid))

    async def _connect_user(self, name: str, user_guid: str) -> str:
        if not self.per_user(name):
            return "failed"
        _, state = await self._user_link(name, user_guid, open_=True)
        return state

    async def user_status(self, name: str, user_guid: str) -> dict[str, Any]:
        """``user_guid``'s state for per-user server ``name`` (nothing is opened)."""
        return await run_on(self._loop, self._user_status(name, user_guid))

    async def _user_status(self, name: str, user_guid: str) -> dict[str, Any]:
        link, state = await self._user_link(name, user_guid, open_=False)
        shown = (link if link is not None else Link(None)).as_dict(self._clock())
        shown["state"] = state
        shown["message"] = state_text(state)
        shown["signed_in"] = state in ("connected", "signed_in", "reconnecting") or (
            state == "failed" and link is not None
        )
        if link is None:
            shown["reason"] = None
        return shown

    async def user_signed_in(self, name: str, user_guid: str) -> str:
        """``user_guid`` signed in to ``name``: reconnect them with their new tokens."""
        return await run_on(self._loop, self._user_signed_in(name, user_guid))

    async def _user_signed_in(self, name: str, user_guid: str) -> str:
        key = (name, user_guid)
        self._expired.discard(key)
        await self._close_user(key)
        return await self._connect_user(name, user_guid)

    async def remove_user_tokens(
        self, name: str, user_guid: str, *, reason: str, revoke: bool = True
    ) -> bool:
        """Remove ``user_guid``'s sign-in to ``name`` (and revoke it, where offered).

        True when tokens were held. The connection is closed first.
        """
        return await run_on(
            self._loop,
            self._remove_user_tokens(name, user_guid, reason=reason, revoke=revoke),
        )

    async def _remove_user_tokens(
        self, name: str, user_guid: str, *, reason: str, revoke: bool
    ) -> bool:
        key = (name, user_guid)
        await self._close_user(key)
        self._expired.discard(key)
        users = self.user_stores()
        if users is None:
            return False
        from spark.database import mcp_tokens as repo

        row = await users.run(repo.get_tokens, user_guid, name)
        if row is None:
            return False
        tokens = await self._open_row(users, row)
        removed = await users.run(repo.delete_tokens, user_guid, name)
        store = users.peek(name, user_guid)
        if store is not None:
            store.held = False
            store.last_failure = None
        logger.info("MCP server %s: sign-in of user %s removed (%s)", name, user_guid, reason)
        client = self._clients.get(name)
        if removed and revoke and tokens is not None and client is not None:
            await self._revoke(client.config, users.store(name, user_guid), tokens)
        return removed

    async def _open_row(self, users: UserStores, row: Any) -> Any:
        from spark.mcp_integration.token_crypto import Sealed, TokenSealError

        try:
            return await asyncio.to_thread(
                users.keys.open,
                row.server_name,
                row.user_guid,
                Sealed(row.key_id, row.nonce, row.ciphertext),
            )
        except TokenSealError:
            return None

    async def _revoke(self, config: MCPServerConfig, store: Any, tokens: Any) -> None:
        revoker = getattr(self._user_client_factory(config, store), "revoke", None)
        if not callable(revoker):
            return
        try:
            await revoker(tokens)
        except Exception as e:  # noqa: BLE001 - revocation is best effort
            logger.info("MCP server %s: revocation failed (%s)", config.name, type(e).__name__)

    async def _remove_server_tokens(self, config: MCPServerConfig, *, reason: str) -> list[str]:
        """Remove every person's tokens of ``config``'s server, revoking each."""
        users = self.user_stores()
        if users is None:
            return []
        from spark.database import mcp_tokens as repo

        name = config.name
        opened: dict[str, Any] = {}
        for summary in await users.run(repo.server_sign_ins, name):
            row = await users.run(repo.get_tokens, summary.user_guid, name)
            if row is not None:
                opened[row.user_guid] = await self._open_row(users, row)
        removed = await users.run(repo.delete_server_tokens, name)
        for key in [k for k in self._user_links if k[0] == name]:
            await self._close_user(key)
        for guid in removed:
            _audit_revoked(name, guid, reason, actor="system")
            tokens = opened.get(guid)
            if tokens is not None:
                await self._revoke(config, users.store(name, guid), tokens)
        users.drop(name)
        if removed:
            logger.info(
                "MCP server %s: %d per-user sign-ins removed (%s)",
                name,
                len(removed),
                reason,
            )
        return removed

    async def sweep(self) -> list[tuple[str, str, str]]:
        """Remove the per-user tokens no longer allowed: their server is not a per-user
        server any more, or their user is not active or no longer granted it.

        Run hourly by each web replica. Returns ``(server, user, reason)`` for each
        removal. A user warden cannot be asked about keeps their sign-in this round.
        """
        return await run_on(self._loop, self._sweep())

    async def _sweep(self) -> list[tuple[str, str, str]]:
        users = self.user_stores()
        database = self.database()
        if users is None or database is None:
            return []
        runtime = getattr(self._app_state, "identity_runtime", None)
        identity = getattr(runtime, "identity", None)
        source = getattr(self._app_state, "instance_settings", None)
        from spark.database import mcp_tokens as repo
        from spark.mcp_integration.servers import grant_permissions, permission_name

        value = source.get("mcp.servers") if source is not None else None
        entries = [e for e in (value or []) if isinstance(e, dict)]
        per_user = {n for n, c in self._clients.items() if is_per_user(c.config)}
        removed: list[tuple[str, str, str]] = []
        resolved: dict[str, Any] = {}
        for server, guid in await users.run(repo.list_token_owners):
            reason: str | None = None
            if server not in per_user:
                reason = "server_not_per_user"
            elif identity is not None:
                if guid not in resolved:
                    resolved[guid] = await _resolve_owner(database, identity, guid)
                access = resolved[guid]
                if access is None:
                    continue  # warden could not be asked: kept this round
                if access.refusal is not None:
                    reason = "user_inactive"
                elif permission_name(server) not in grant_permissions(entries, access.roles):
                    reason = "grant_removed"
            if reason is None:
                continue
            if await self._remove_user_tokens(server, guid, reason=reason, revoke=True):
                _audit_revoked(server, guid, reason, actor="system")
                removed.append((server, guid, reason))
        return removed

    # -- Tools -----------------------------------------------------------------------

    async def _discover(self) -> list[dict[str, Any]]:
        """Every tool across all connected servers (cached)."""
        if self._tools_cache is not None and not self._discovery_due():
            return self._tools_cache

        tools: list[dict[str, Any]] = []
        for name, client in list(self._clients.items()):
            if is_per_user(client.config):
                if name not in self._server_tools:
                    await self._discover_per_user(name)
                tools.extend(dict(t) for t in self._server_tools.get(name, []))
                continue
            if not _usable(client):
                continue
            try:
                server_tools = await asyncio.wait_for(client.list_tools(), timeout=5.0)
                tools.extend(server_tools)
            except Exception as e:
                logger.warning("Failed to list tools from %s: %s", client.name, e)

        self._tools_cache = tools
        return tools

    def _discovery_due(self) -> bool:
        """Whether a per-user server still lacks its tool list and may be tried again."""
        if not self._discover_with_others or self.user_stores() is None:
            return False
        now = self._clock()
        return any(
            is_per_user(c.config)
            and n not in self._server_tools
            and now - self._discovery_tried.get(n, now - _DISCOVERY_RETRY) >= _DISCOVERY_RETRY
            for n, c in self._clients.items()
        )

    async def _discover_per_user(self, name: str) -> None:
        """List per-user server ``name``'s tools through a signed-in person's connection
        (the most recently active), when none is open here (see the class)."""
        for key, link in list(self._user_links.items()):
            if key[0] == name and link.state == "connected":
                await self._list_user_tools(name, link)
                return
        if not self._discover_with_others:
            return
        now = self._clock()
        tried = self._discovery_tried.get(name)
        if tried is not None and now - tried < _DISCOVERY_RETRY:
            return
        self._discovery_tried[name] = now
        users = self.user_stores()
        if users is None:
            return
        from spark.database import mcp_tokens as repo

        signed = await users.run(repo.server_sign_ins, name)
        signed.sort(key=lambda s: s.last_used_at or s.refreshed_at, reverse=True)
        for summary in signed[:3]:
            _, state = await self._user_link(name, summary.user_guid, open_=True)
            if state == "connected" and name in self._server_tools:
                logger.info(
                    "MCP server %s: tools listed through the sign-in of user %s",
                    name,
                    summary.user_guid,
                )
                return

    async def refresh_server(self, name: str) -> RefreshResult:
        """Re-list one server's tools, replacing only its entries in the cache.

        A dropped server is reconnected first. Other servers are neither listed nor
        reconnected. A server that fails or times out keeps its old list and the
        result carries the error. Raises ``KeyError`` for an unknown server. A per-user
        server is listed through a connection open on this replica.
        """
        return await run_on(self._loop, self._refresh_server(name))

    async def _refresh_server(self, name: str) -> RefreshResult:
        client = self._clients.get(name)
        if client is None:
            raise KeyError(name)
        if self._tools_cache is None:
            await self._discover()
        cache = self._tools_cache or []
        before = [t for t in cache if t.get("server") == name]
        result = RefreshResult(server=name, tools=list(before))
        if is_per_user(client.config):
            user = next(
                (
                    link.client
                    for key, link in self._user_links.items()
                    if key[0] == name and link.state == "connected"
                ),
                None,
            )
            if user is None:
                result.error = "No one signed in to this server is connected on this replica."
                return result
            client = user
        try:
            if not client.connected and not await client.connect():
                result.error = "The server could not be reached."
                return result
            fresh = await asyncio.wait_for(client.list_tools(), timeout=REFRESH_TIMEOUT)
        except TimeoutError:
            result.error = "The server timed out listing its tools."
            return result
        except Exception as e:  # noqa: BLE001 - a failing server keeps its old list
            logger.warning("Failed to refresh tools from %s: %s", name, e)
            result.error = f"The server failed to list its tools: {e}"
            return result
        if name in self._server_tools:
            self._server_tools[name] = [dict(t) for t in fresh]
        old = {str(t.get("name")): t for t in before}
        new = {str(t.get("name")): t for t in fresh}
        result.added = sorted(set(new) - set(old))
        result.removed = sorted(set(old) - set(new))
        result.changed = sorted(
            n
            for n in set(old) & set(new)
            if (old[n].get("description"), old[n].get("inputSchema"))
            != (new[n].get("description"), new[n].get("inputSchema"))
        )
        result.tools = list(fresh)
        # Rebuild in server order so the others keep their place; one assignment, no await.
        merged: list[dict[str, Any]] = []
        placed = False
        for tool in self._tools_cache or []:
            if tool.get("server") == name:
                if not placed:
                    merged.extend(fresh)
                    placed = True
            else:
                merged.append(tool)
        if not placed:
            merged.extend(fresh)
        self._tools_cache = merged
        return result

    async def list_all_tools(self, *, permissions: Scope = UNSCOPED) -> list[dict[str, Any]]:
        """The tools of the connected servers a caller with ``permissions`` may use."""
        tools = await run_on(self._loop, self._discover())
        return [t for t in tools if self._granted(str(t.get("server")), permissions)]

    async def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        server_name: str | None = None,
        permissions: Scope = UNSCOPED,
        user_guid: str | None = None,
        conversation_id: Any = None,
    ) -> dict[str, Any]:
        """Call a tool, optionally on a named server, for a caller with ``permissions``.

        Raises :class:`MCPToolRefused` when the server is not granted (server
        mode) and ``ValueError`` when no server has the tool. A shared server that is
        not connected (reconnecting, failed, or its connection lost with the call,
        which is noted first) answers a result saying so (``isError`` and
        ``mcpStatus``); a call that fails on a connection still open raises. A
        per-user server is called with ``user_guid``'s own connection; when they are
        not signed in, their sign-in was refused (also during the call), or it is not
        connected, the result says so (``isError``, ``mcpStatus`` and, for a sign-in,
        ``signInRequired``). Every outcome is audited.
        """
        return await run_on(
            self._loop,
            self._call_tool(
                tool_name,
                arguments,
                server_name,
                permissions,
                user_guid,
                conversation_id,
            ),
        )

    async def _call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        server_name: str | None,
        permissions: Scope,
        user_guid: str | None,
        conversation_id: Any,
    ) -> dict[str, Any]:

        def report(result: str, server: str | None, refused: bool = False) -> None:
            _audit(
                refused,
                result,
                server=server,
                tool=tool_name,
                user_guid=user_guid,
                conversation_id=conversation_id,
            )

        if server_name is None:
            owners = [str(t["server"]) for t in await self._discover() if t["name"] == tool_name]
            granted = [s for s in owners if self._granted(s, permissions)]
            if granted:
                server_name = granted[0]
            elif owners:
                report("refused", owners[0], refused=True)
                self._forget_ungranted(owners[0], user_guid)
                raise MCPToolRefused(f"MCP server '{owners[0]}' is not available to you")
            elif _server_mode() and not isinstance(permissions, (set, frozenset, list, tuple)):
                report("refused", None, refused=True)
                raise MCPToolRefused(f"MCP tool '{tool_name}' is not available to you")
            else:
                report("unavailable", None)
                raise ValueError(f"Tool '{tool_name}' not found on any connected server")
        elif not self._granted(server_name, permissions):
            report("refused", server_name, refused=True)
            self._forget_ungranted(server_name, user_guid)
            raise MCPToolRefused(f"MCP server '{server_name}' is not available to you")

        if self.per_user(server_name):
            return await self._call_per_user(server_name, tool_name, arguments, user_guid, report)

        client = self._clients.get(server_name)
        if not client or not _usable(client):
            link = self._links.get(server_name) if client is not None else None
            state = "failed"
            if link is not None:
                if link.state == "connected":
                    self._note_lost((server_name, ""), link)
                self._kick((server_name, ""), link)
                state = link.state
            report("unavailable", server_name)
            return unavailable_result(server_name, state, per_user=False)
        try:
            result = await client.call_tool(tool_name, arguments)
        except Exception:
            report("failed", server_name)
            if client.connected:
                raise  # the server is still there: the call itself failed
            # The connection went with the call: note the loss, and say so.
            link = self._links.get(server_name)
            state = "failed"
            if link is not None:
                self._note_lost((server_name, ""), link)
                state = link.state
            return unavailable_result(server_name, state, per_user=False)
        except BaseException:
            report("failed", server_name)
            raise
        report("error" if result.get("isError") else "success", server_name)
        return result

    async def _call_per_user(
        self,
        name: str,
        tool_name: str,
        arguments: dict[str, Any],
        user_guid: str | None,
        report: Callable[..., None],
    ) -> dict[str, Any]:
        if not user_guid:
            report("refused", name, refused=True)
            raise MCPToolRefused(f"MCP server '{name}' needs the person calling it")
        key = (name, user_guid)
        link, state = await self._user_link(name, user_guid, open_=True)
        if link is None or state != "connected":
            if link is not None:
                self._kick(key, link)
            report("sign_in_required" if state in SIGN_IN_STATES else "unavailable", name)
            return unavailable_result(name, state, per_user=True)
        link.in_use += 1
        link.last_used = self._clock()
        try:
            result: dict[str, Any] = await link.client.call_tool(tool_name, arguments)
        except BaseException as exc:
            link.in_use -= 1
            if isinstance(exc, Exception) and await self._refused_during(key, link):
                self._expired.add(key)
                report("sign_in_required", name)
                await self._close_user(key)
                return unavailable_result(name, "sign_in_expired", per_user=True)
            report("failed", name)
            if not link.client.connected:
                self._note_lost(key, link)
            raise
        link.in_use -= 1
        self._touch(name, user_guid)
        report("error" if result.get("isError") else "success", name)
        return result

    async def _refused_during(self, key: _Key, link: Link) -> bool:
        """Whether a failed per-user call failed because the person's sign-in was refused.

        Either the client recorded conduit's sign-in failure, or the failure surfaced as
        a lost connection: conduit refused the refresh inside the call's request, which
        ends the session, and dropped the person's tokens. Tokens gone after a call
        made with them mean the sign-in was refused (question 129).
        """
        if getattr(link.client, "last_failure", None) in SIGN_IN_FAILURES:
            return True
        if not getattr(link.client, "is_oauth", False):
            return False
        try:
            return not await self._has_tokens(key[0], key[1])
        except Exception as e:  # noqa: BLE001 - unknown: reported as the failure it was
            logger.warning("MCP server %s: sign-in not checked (%s)", key[0], type(e).__name__)
            return False

    def _touch(self, name: str, user_guid: str) -> None:
        users = self.user_stores()
        if users is None:
            return
        from spark.database import mcp_tokens as repo

        async def touch() -> None:
            try:
                await users.run(repo.touch_tokens, user_guid, name)
            except Exception:  # noqa: BLE001 - only the last-used time
                pass

        asyncio.get_running_loop().create_task(touch())

    def _forget_ungranted(self, name: str, user_guid: str | None) -> None:
        """A caller no longer granted a per-user server loses their sign-in to it."""
        if not user_guid or not self.per_user(name) or self.user_stores() is None:
            return

        async def forget() -> None:
            try:
                if await self._remove_user_tokens(
                    name, user_guid, reason="grant_removed", revoke=True
                ):
                    _audit_revoked(name, user_guid, "grant_removed", actor="system")
            except Exception as e:  # noqa: BLE001 - the sweep removes it later
                logger.warning("MCP server %s: sign-in not removed (%s)", name, type(e).__name__)

        asyncio.get_running_loop().create_task(forget())

    # -- Sign-in (per-user servers) ----------------------------------------------------

    async def start_user_sign_in(
        self, name: str, user_guid: str, redirect_uri: str, *, actor: dict[str, Any]
    ) -> SignInStarted:
        """Start ``user_guid``'s own sign-in to per-user server ``name``.

        The person is fixed here; the callback stores tokens for them alone.
        """
        return await run_on(
            self._loop, self._start_user_sign_in(name, user_guid, redirect_uri, actor)
        )

    async def _start_user_sign_in(
        self, name: str, user_guid: str, redirect_uri: str, actor: dict[str, Any]
    ) -> SignInStarted:
        from spark.mcp_integration.oauth import SignInStarted

        client = self._clients.get(name)
        store = self.user_store(name, user_guid)
        if client is None or store is None or not self.per_user(name):
            return SignInStarted("failed", reason="store")
        maker = getattr(self._user_client_factory(client.config, store), "oauth_client", None)
        if maker is None:
            return SignInStarted("failed", reason="sign_in_failed")
        from spark.mcp_integration.relay import relay_for

        relay = relay_for(self)
        await relay.ensure_listening()
        started = await self.sign_ins.start(
            name, maker, redirect_uri, store=store, actor=actor, user_guid=user_guid
        )
        if started.state == "redirect" and started.nonce:
            await self._record_pending(name, user_guid, started.nonce, relay.replica_id)
        return started

    async def _record_pending(self, name: str, user_guid: str, nonce: str, replica: str) -> None:
        """Record the sign-in for a callback reaching another replica (no secret)."""
        from datetime import UTC, datetime, timedelta

        from spark.database import mcp_tokens as repo
        from spark.mcp_integration.oauth import SIGN_IN_SECONDS, binding_of

        users = self.user_stores()
        if users is None:
            return
        expires = datetime.now(UTC) + timedelta(seconds=SIGN_IN_SECONDS)
        try:
            await users.run(
                repo.put_pending,
                user_guid,
                name,
                binding=binding_of(nonce),
                replica=replica,
                expires_at=repo.stamp(expires),
            )
        except Exception as e:  # noqa: BLE001 - the callback can still come back here
            logger.warning("MCP sign-in for %s not recorded (%s)", name, type(e).__name__)

    async def signed_in_users(self, name: str) -> list[dict[str, Any]]:
        """Who is signed in to per-user server ``name``: guid, times and state (no token).

        Deliberately across users: the administrator's view.
        """
        return await run_on(self._loop, self._signed_in_users(name))

    async def _signed_in_users(self, name: str) -> list[dict[str, Any]]:
        users = self.user_stores()
        if users is None:
            return []
        from spark.database import mcp_tokens as repo

        shown: list[dict[str, Any]] = []
        for summary in await users.run(repo.server_sign_ins, name):
            link = self._user_links.get((name, summary.user_guid))
            shown.append(
                {
                    "user_guid": summary.user_guid,
                    "state": link.state if link is not None else "signed_in",
                    "signed_in_at": summary.created_at,
                    "refreshed_at": summary.refreshed_at,
                    "last_used_at": summary.last_used_at,
                    "expires_at": summary.expires_at,
                }
            )
        return shown

    # -- Administration (the settings endpoints) ------------------------------------

    async def connect_server(self, config: MCPServerConfig) -> bool:
        """Register ``config`` in place of any server of that name and connect it."""
        return await run_on(self._loop, self._connect_server(config))

    async def _connect_server(self, config: MCPServerConfig) -> bool:
        if config.name in self._clients:
            await self._drop(config.name)
        self.add_server(config)
        client = self._clients.get(config.name)
        connected = False
        if client is not None and not is_per_user(config):
            connected = await self._connect((config.name, ""), self._link(config.name))
        self._tools_cache = None
        await self._discover()
        return connected

    async def set_enabled(self, name: str, enabled: bool) -> None:
        """Connect or disconnect a registered server, keeping it registered."""
        await run_on(self._loop, self._set_enabled(name, enabled))

    async def _set_enabled(self, name: str, enabled: bool) -> None:
        client = self._clients.get(name)
        if client is None:
            return
        if is_per_user(client.config):
            if not enabled:
                for key in [k for k in self._user_links if k[0] == name]:
                    await self._close_user(key)
            self._tools_cache = None
            await self._discover()
            return
        if enabled and not client.connected:
            if await self._connect((name, ""), self._link(name)):
                logger.info("MCP server '%s' re-enabled and connected", name)
        elif not enabled and client.connected:
            link = self._links.pop(name, None)
            if link is not None:
                link.stop()
            await client.disconnect()
            logger.info("MCP server '%s' disabled and disconnected", name)
        self._tools_cache = None
        await self._discover()

    async def remove_server(self, name: str) -> None:
        """Disconnect and forget a server."""
        await run_on(self._loop, self._remove_server(name))

    async def _remove_server(self, name: str) -> None:
        if name in self._clients:
            await self._drop(name)
        self._tools_cache = None

    async def probe(self, client: ClientLike) -> list[dict[str, Any]] | None:
        """Connect ``client`` (not registered), list its tools and disconnect it.

        ``None`` when it does not connect. Runs on the manager's loop, as every
        session does.
        """
        return await run_on(self._loop, _probe(client))

    def get_server_timeout(
        self, *, server_name: str | None = None, tool_name: str | None = None
    ) -> float:
        """Get the configured timeout for a server or tool's owning server."""
        if server_name and server_name in self._clients:
            return self._clients[server_name].config.timeout

        if tool_name and self._tools_cache:
            for tool in self._tools_cache:
                if tool["name"] == tool_name:
                    srv = tool["server"]
                    if srv in self._clients:
                        return self._clients[srv].config.timeout

        return 30.0

    def invalidate_cache(self) -> None:
        """Clear the tools cache to force re-discovery."""
        self._tools_cache = None

    @classmethod
    def from_config(
        cls,
        config: dict[str, Any],
        *,
        secrets: SecretResolver | None = None,
        tokens: SecretsLike | None = None,
    ) -> MCPManager:
        """Create an MCPManager from a config dict (``config.yaml``; personal mode).

        Expected format::

            mcp:
              servers:
                - name: my-server
                  transport: stdio
                  command: npx
                  args: ["-y", "@example/mcp-server"]
                  env:
                    API_KEY: secret://example_key
                  auth_type: bearer
                  auth_token: "..."
                  timeout: 30
                  ssl_verify: true

        A server never reads ``config.yaml``'s ``mcp`` section: in server mode the
        servers come from the instance settings, so this returns an empty manager
        and warns when the section lists servers.
        """
        from spark.mcp_integration.servers import to_config

        manager = cls(secrets=secrets, tokens=tokens)
        servers = config.get("mcp", {}).get("servers", [])
        if _server_mode():
            if servers:
                logger.warning(
                    "Ignoring config.yaml's mcp section (%d servers): server mode reads "
                    "mcp.servers from the instance settings",
                    len(servers),
                )
            return manager

        for srv in servers:
            manager.add_server(to_config(srv, None))

        return manager


async def _resolve_owner(database: Any, identity: Any, user_guid: str) -> Any:
    """``user_guid``'s standing in warden (on the database's loop); ``None`` when warden
    could not be asked."""
    from spark.scheduler.owners import WardenOwners

    try:
        return await run_on(database.loop, WardenOwners(identity, database).resolve(user_guid))
    except Exception as e:  # noqa: BLE001 - an unresolved user keeps their sign-in this round
        logger.warning("MCP sweep: user %s not resolved (%s)", user_guid, type(e).__name__)
        return None


async def _probe(client: ClientLike) -> list[dict[str, Any]] | None:
    if not await client.connect():
        return None
    try:
        return await client.list_tools()
    finally:
        await client.disconnect()
