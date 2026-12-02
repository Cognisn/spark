"""One MCP server, reached through conduit's MCP client over the official SDK (M2).

:class:`MCPClient` keeps the interface SPARK's manager has always used (connect,
list tools, call a tool, disconnect, each answering in SPARK's shapes) and leaves
the transports to :class:`conduit.mcp.McpConnection`: stdio, streamable HTTP and
SSE, one task per connection, timeouts and clean shutdown.

Settings. A :class:`MCPServerConfig` becomes conduit's ``McpServerSettings`` at
every connect, so a changed credential is read again on the next connection:

* conduit holds credentials only as ``secret://`` references (A9). A value that is
  already a reference (a personal ``config.yaml`` may say ``secret://name``) is
  resolved through SPARK's resolver over konfig, given as ``secrets``; a value
  SPARK has already read from konfig's secrets store (server mode, through
  :func:`spark.mcp_integration.servers.to_config`) or from ``config.yaml`` is held
  for this connection only, under a reference of its own.
* A bearer token and an API key are conduit's own ``BearerTokenAuth`` and
  ``ApiKeyAuth``. Basic credentials and custom headers, which conduit does not
  offer, are added to each HTTP request to the server's own origin by a transport
  of SPARK's (:class:`_HeaderTransport`), never to an authorisation server; the
  transport also carries ``ssl_verify: false``.
* OAuth is conduit's ``OAuthAuth`` (:mod:`spark.mcp_integration.oauth`): a
  pre-registered client id with an optional client secret (a reference, resolved
  like the others) and the issuer it pins, or dynamic registration; tokens live
  only in the server's token store. A connection never signs in: with no usable
  tokens it fails with conduit's ``sign_in_required``, and an administrator signs
  in from the settings page.
* conduit names a server ``^[a-z][a-z0-9]*(_[a-z0-9]+)*$`` (at most 32
  characters); SPARK's names are wider, so conduit is given a name derived from
  SPARK's (:func:`conduit_name`). SPARK's own name is what SPARK reports.
* stdio runs a command on the host and is refused in server mode here as well as
  where servers are configured (A12).

Session recovery. A streamable HTTP server that restarts (or expires a session)
answers the old ``Mcp-Session-Id`` with 404 Not Found, and conduit reports the call
only as ``rejected``. Every HTTP request of a streamable HTTP connection passes
through a transport of SPARK's (:class:`_SessionWatch`) that notes such a 404, and
what became of each tool call's own POST. When the session is gone (that 404, or a
connection whose transport ended), the client opens one new session for the same
server, with the same settings, credentials and token store, shared by every call
that found the old one dead (:meth:`MCPClient._reopen`). A listing is then retried
once. A tool call is retried once only when its own POST was answered with that
404, or refused before it was sent: anything else (an answer, a broken stream, no
POST seen) may mean the server ran the tool, so the failure is returned and the
next call uses the new session. A tool is never run twice.

Results. conduit renders a tool result as text (binary content described, never
passed on). This client returns it unframed: the conversation manager frames and
inspects every MCP result as untrusted content (A16), so it is framed once, by
SPARK. conduit's tool bridge, which frames results itself, is not used.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import re
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from typing import Any, Final
from urllib.parse import urlsplit

import httpx2
from conduit import ConduitError, SecretRef, SecretResolver
from conduit.core.backends import TokenStore
from conduit.mcp import (
    ApiKeyAuth,
    BearerTokenAuth,
    McpAuthError,
    McpConnection,
    McpError,
    McpFailure,
    McpServerSettings,
    NoAuth,
    OAuthAuth,
    OAuthClient,
    SignInHook,
    SseTransport,
    StdioTransport,
    StreamableHttpTransport,
)
from pydantic import SecretStr, ValidationError

__all__ = [
    "MCPClient",
    "MCPServerConfig",
    "StdioRefused",
    "conduit_name",
]

logger = logging.getLogger(__name__)

#: The task class every bridged server serves. SPARK decides who may use a server
#: (``spark.mcp.<server>``), so conduit's per-task grant is not used.
TASK_CLASS: Final = "spark"
#: Reference names for values held for one connection (never stored anywhere).
_HELD_PREFIX: Final = "spark.mcp.held/"
_CONDUIT_NAME_LIMIT: Final = 32


@dataclass
class MCPServerConfig:
    """Configuration for a single MCP server."""

    name: str
    transport: str = "stdio"  # stdio | http | sse
    enabled: bool = True

    # Stdio transport
    command: str | None = None
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict, repr=False)

    # HTTP/SSE transport
    url: str | None = None

    # Authentication (credentials are never shown in a repr)
    auth_type: str = "none"  # none | bearer | api_key | basic | custom | oauth
    auth_token: str | None = field(default=None, repr=False)
    auth_header_name: str = "X-API-Key"
    basic_username: str | None = None
    basic_password: str | None = field(default=None, repr=False)
    custom_headers: dict[str, str] = field(default_factory=dict, repr=False)

    # OAuth (conduit's OAuthAuth): no client id means dynamic registration
    oauth_client_id: str | None = None
    oauth_client_secret: str | None = field(default=None, repr=False)
    oauth_issuer: str | None = None
    oauth_scopes: list[str] = field(default_factory=list)
    #: Changed by each sign-in and sign-out, so every replica reconnects the server.
    oauth_session: str | None = None
    #: ``shared`` (one sign-in for the instance) or ``per_user`` (server mode only:
    #: each person signs in as themselves; see :mod:`spark.mcp_integration.user_tokens`).
    sign_in_mode: str = "shared"

    # Connection
    timeout: float = 30.0
    ssl_verify: bool = True


class StdioRefused(PermissionError):
    """A stdio server was asked for in server mode (A12)."""


def conduit_name(name: str) -> str:
    """The name conduit knows server ``name`` by: lower-case words joined by ``_``."""
    local = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    if not local or not local[0].isalpha():
        local = f"mcp_{local}"
    return local[:_CONDUIT_NAME_LIMIT].rstrip("_") or "mcp"


def _server_mode() -> bool:
    from spark import mode

    try:
        return mode.is_server()
    except RuntimeError:
        # A process that never configured its mode (a test, a script) is personal.
        return False


class _Secrets:
    """SPARK's resolver for one connection: held values first, then konfig (A9)."""

    def __init__(self, held: Mapping[str, str], fallback: SecretResolver | None) -> None:
        self._held = dict(held)
        self._fallback = fallback

    async def resolve(self, ref: SecretRef) -> SecretStr:
        if ref.name in self._held:
            return SecretStr(self._held[ref.name])
        if self._fallback is None:
            from conduit import SecretUnavailable

            raise SecretUnavailable(f"{ref} has no secret resolver")
        return await self._fallback.resolve(ref)

    def __repr__(self) -> str:
        return f"_Secrets(<{len(self._held)} held>, {self._fallback!r})"


class _References:
    """Turns configured credential values into references for conduit's settings."""

    def __init__(self) -> None:
        self.held: dict[str, str] = {}

    def __call__(self, key: str, value: str) -> SecretRef:
        if value.startswith("secret://"):
            return SecretRef.parse(value)
        name = _HELD_PREFIX + key
        self.held[name] = value
        return SecretRef(name)


class _HeaderTransport(httpx2.AsyncBaseTransport):
    """Adds the headers conduit's authentication does not send (basic, custom)."""

    def __init__(
        self, inner: httpx2.AsyncBaseTransport, headers: Mapping[str, str], origin: str
    ) -> None:
        self._inner = inner
        self._headers = dict(headers)
        self._origin = origin

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        # Only the MCP server's own origin: an OAuth request to an authorisation
        # server never carries the server's credentials.
        if _origin(str(request.url)) == self._origin:
            for name, value in self._headers.items():
                request.headers[name] = value
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()


#: Outcomes of one POST, as :class:`_SessionWatch` saw them.
_SENDING: Final = "sending"
_GONE: Final = "gone"  # 404 for a session id: the server did not run the request
_UNSENT: Final = "unsent"  # refused before the request was sent
_ANSWERED: Final = "answered"
_BROKEN: Final = "broken"  # failed after the request may have been sent
_NOT_RUN: Final = frozenset({_GONE, _UNSENT})
#: conduit's failures a session that is gone can show; others are never retried.
_SESSION_FAILURES: Final = frozenset({McpFailure.REJECTED, McpFailure.CLOSED})


def _signature(tool_name: Any, arguments: Any) -> str:
    """A tool call as its POST carries it (its name and arguments), for matching."""
    return json.dumps([tool_name, arguments], sort_keys=True, separators=(",", ":"), default=str)


class _Ticket:
    """What became of every POST that carried one tool call (its name and arguments)."""

    def __init__(self, signature: str) -> None:
        self.signature = signature
        self.outcomes: list[str] = []

    def not_run(self) -> bool:
        """Whether the server cannot have run the call: seen, and never answered."""
        return bool(self.outcomes) and all(o in _NOT_RUN for o in self.outcomes)


class _SessionWatch(httpx2.AsyncBaseTransport):
    """Notes what a streamable HTTP server did with this connection's requests.

    One per connection. :attr:`gone` is set when the server's own origin answers a
    request carrying a session id with 404 (the session no longer exists). A tool
    call's POST is matched to the open tickets with the same name and arguments, so
    two identical calls in flight share their outcomes and neither is retried
    unless neither ran. Nothing of a request or a response is kept beyond that.
    """

    def __init__(self, inner: httpx2.AsyncBaseTransport, origin: str) -> None:
        self._inner = inner
        self._origin = origin
        self._tickets: list[_Ticket] = []
        self.gone = False

    def expect(self, tool_name: str, arguments: Any) -> _Ticket:
        ticket = _Ticket(_signature(tool_name, arguments))
        self._tickets.append(ticket)
        return ticket

    def forget(self, ticket: _Ticket) -> None:
        if ticket in self._tickets:
            self._tickets.remove(ticket)

    def _matching(self, request: httpx2.Request) -> list[_Ticket]:
        if request.method != "POST" or not self._tickets:
            return []
        try:
            message = json.loads(request.content)
        except (httpx2.RequestNotRead, ValueError):
            return []
        if not isinstance(message, dict) or message.get("method") != "tools/call":
            return []
        params = message.get("params") or {}
        signature = _signature(params.get("name"), params.get("arguments") or {})
        return [t for t in self._tickets if t.signature == signature]

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        if _origin(str(request.url)) != self._origin:
            return await self._inner.handle_async_request(request)
        tickets = self._matching(request)
        marks = [(t, len(t.outcomes)) for t in tickets]
        for ticket in tickets:
            ticket.outcomes.append(_SENDING)

        def settle(outcome: str) -> None:
            for ticket, index in marks:
                ticket.outcomes[index] = outcome

        try:
            response = await self._inner.handle_async_request(request)
        except (httpx2.ConnectError, httpx2.ConnectTimeout):
            settle(_UNSENT)
            raise
        except BaseException:
            settle(_BROKEN)
            raise
        session = "mcp-session-id" in request.headers
        if response.status_code == 404 and session:
            self.gone = True
            settle(_GONE)
        else:
            settle(_ANSWERED)
        return response

    async def aclose(self) -> None:
        await self._inner.aclose()


def _origin(url: str) -> str:
    try:
        parts = urlsplit(url)
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return ""
    return f"{parts.scheme.lower()}://{(parts.hostname or '').lower()}:{port}"


class MCPClient:
    """Client for a single MCP server, over :class:`conduit.mcp.McpConnection`.

    ``secrets`` is SPARK's resolver over konfig, for credentials configured as
    ``secret://`` references; ``tokens`` is the server's OAuth token store
    (:func:`spark.mcp_integration.oauth.token_store`), needed by an OAuth server.
    ``http_transport`` replaces the network transport (tests). :meth:`connect`
    reports any failure as ``False`` (logged with SPARK's name for the server and
    conduit's failure class, kept as :attr:`last_failure`).
    """

    def __init__(
        self,
        config: MCPServerConfig,
        *,
        secrets: SecretResolver | None = None,
        tokens: TokenStore | None = None,
        http_transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._config = config
        self._secrets = secrets
        self._tokens = tokens
        self._network = http_transport
        self._connection: McpConnection | None = None
        #: The watch of the open streamable HTTP connection, or None.
        self._watch: _SessionWatch | None = None
        #: Held while a lost session is re-opened, so concurrent calls open one.
        self._reopening = asyncio.Lock()
        #: Listings and calls in flight on each connection (see :meth:`_use`).
        self._users: dict[McpConnection, int] = {}
        #: conduit's failure class from the last failed connection, or None.
        self.last_failure: str | None = None

    @property
    def name(self) -> str:
        return self._config.name

    @property
    def connected(self) -> bool:
        connection = self._connection
        return connection is not None and connection.connected

    @property
    def lost(self) -> bool:
        """Whether a connection was opened and its session has since ended.

        A lost session is re-opened by the next listing or call (see the module);
        a server never connected, or disconnected on purpose, is not lost.
        """
        connection = self._connection
        return connection is not None and not connection.connected

    @property
    def config(self) -> MCPServerConfig:
        return self._config

    def __repr__(self) -> str:
        return f"MCPClient({self.name!r}, connected={self.connected})"

    # -- Settings ------------------------------------------------------------------

    def _build_auth_headers(self) -> dict[str, str]:
        """Every authentication header the configuration describes, as values."""
        headers: dict[str, str] = {}
        config = self._config
        auth = config.auth_type
        if auth == "bearer" and config.auth_token:
            headers["Authorization"] = f"Bearer {config.auth_token}"
        elif auth == "api_key" and config.auth_token:
            headers[config.auth_header_name] = config.auth_token
        elif auth == "basic" and config.basic_username:
            headers.update(self._basic_header())
        elif auth == "custom":
            headers.update(config.custom_headers)
        return headers

    def _basic_header(self) -> dict[str, str]:
        config = self._config
        creds = f"{config.basic_username}:{config.basic_password or ''}"
        return {"Authorization": f"Basic {base64.b64encode(creds.encode()).decode()}"}

    def _extra_headers(self) -> dict[str, str]:
        """The headers SPARK adds itself: basic credentials and custom headers."""
        headers: dict[str, str] = {}
        if self._config.auth_type == "basic" and self._config.basic_username:
            headers.update(self._basic_header())
        headers.update(self._config.custom_headers)
        return headers

    def settings(self) -> tuple[McpServerSettings, _Secrets]:
        """conduit's settings for this server, and the resolver for their references.

        Raises :class:`StdioRefused` for stdio in server mode, ``ValueError`` for a
        configuration conduit refuses (its message names fields, never values).
        """
        config = self._config
        refs = _References()
        transport: StdioTransport | StreamableHttpTransport | SseTransport
        auth: NoAuth | BearerTokenAuth | ApiKeyAuth | OAuthAuth = NoAuth()
        if config.transport == "stdio":
            if _server_mode():
                raise StdioRefused(
                    "stdio MCP servers run a command on the host and are not available "
                    "in server mode"
                )
            if not config.command:
                raise ValueError("stdio transport requires 'command'")
            transport = StdioTransport(
                command=config.command,
                args=tuple(config.args),
                secret_env={k: refs(f"env/{k}", str(v)) for k, v in config.env.items()},
            )
        elif config.transport in ("http", "sse"):
            if not config.url:
                raise ValueError(f"{config.transport.upper()} transport requires 'url'")
            kind = StreamableHttpTransport if config.transport == "http" else SseTransport
            transport = kind(url=config.url)
            if config.auth_type == "bearer" and config.auth_token:
                auth = BearerTokenAuth(token=refs("auth_token", config.auth_token))
            elif config.auth_type == "api_key" and config.auth_token:
                auth = ApiKeyAuth(
                    key=refs("auth_token", config.auth_token), header=config.auth_header_name
                )
            elif config.auth_type == "oauth":
                secret = config.oauth_client_secret
                auth = OAuthAuth(
                    client_id=config.oauth_client_id or None,
                    client_secret=refs("oauth_client_secret", secret) if secret else None,
                    issuer=config.oauth_issuer or None,
                    scopes=tuple(config.oauth_scopes),
                    client_name="Spark",
                )
        else:
            raise ValueError(f"unknown transport: {config.transport}")
        settings = McpServerSettings(
            name=conduit_name(config.name),
            transport=transport,
            auth=auth,
            task_classes=frozenset({TASK_CLASS}),
            connect_timeout=config.timeout,
            call_timeout=config.timeout,
            list_timeout=config.timeout,
        )
        return settings, _Secrets(refs.held, self._secrets)

    def _http_transport(self) -> httpx2.AsyncBaseTransport | None:
        """SPARK's HTTP transport, when headers, certificate checks or a session need one.

        Streamable HTTP always has one, ending in a :class:`_SessionWatch`.
        """
        if self._config.transport == "stdio":
            return None
        extra = self._extra_headers()
        watched = self._config.transport == "http"
        if not extra and self._config.ssl_verify and self._network is None and not watched:
            return None
        # verify=False only when the administrator turned certificate checks off.
        # trust_env off, as conduit's own client: the environment adds nothing.
        inner = self._network or httpx2.AsyncHTTPTransport(
            verify=bool(self._config.ssl_verify), trust_env=False
        )
        origin = _origin(self._config.url or "")
        transport = _HeaderTransport(inner, extra, origin) if extra else inner
        return _SessionWatch(transport, origin) if watched else transport

    @property
    def is_oauth(self) -> bool:
        return self._config.auth_type == "oauth" and self._config.transport != "stdio"

    def oauth_client(self, sign_in: SignInHook | None) -> OAuthClient:
        """conduit's OAuth client for this server, with ``sign_in`` as its hook.

        It shares this client's token store, so its lock and its tokens are the
        server's. Raises ``ValueError`` when the server does not use OAuth.
        """
        if not self.is_oauth or self._tokens is None:
            raise ValueError("this MCP server does not use OAuth")
        settings, secrets = self.settings()
        return OAuthClient(
            settings,
            resource=str(self._config.url),
            store=self._tokens,
            sign_in=sign_in,
            secrets=secrets,
            http_transport=self._http_transport(),
        )

    async def revoke(self, tokens: Any) -> bool:
        """Ask the authorisation server to revoke ``tokens`` (RFC 7009), best effort.

        The client is the configured one, or the server's dynamic registration in this
        client's token store. See :mod:`spark.mcp_integration.revoke`.
        """
        from spark.mcp_integration.revoke import revoke_tokens

        if not self.is_oauth:
            return False
        client_id = self._config.oauth_client_id or None
        secret = self._config.oauth_client_secret or None
        if client_id is None and self._tokens is not None:
            try:
                registration = await self._tokens.get(f"mcp:{conduit_name(self.name)}:client")
            except Exception:  # noqa: BLE001 - revocation is best effort
                registration = None
            if registration is not None:
                client_id = registration.access_token.get_secret_value()
                held = registration.refresh_token
                secret = held.get_secret_value() if held is not None else None
        return await revoke_tokens(
            tokens,
            server=self.name,
            client_id=client_id,
            client_secret=secret,
            http_transport=self._network,
        )

    def _auth_failed(self, reason: str) -> None:
        """Record an OAuth failure on the store and, past sign-in, audit it."""
        self.last_failure = reason
        store = self._tokens
        if store is not None and hasattr(store, "last_failure"):
            store.last_failure = reason
        if reason == "sign_in_required" and not _held(store):
            return  # never signed in: nothing was refused
        from spark.identity import audit

        audit.submit(
            audit.MCP_OAUTH_REFRESH_FAILED,
            "failure",
            resource_type="mcp_server",
            resource_id=self.name,
            details={"server": self.name, "reason": reason},
        )
        logger.warning("MCP server '%s' needs a new OAuth sign-in (%s)", self.name, reason)

    # -- Lifecycle -----------------------------------------------------------------

    async def connect(self) -> bool:
        """Connect to the MCP server. Returns True on success, False on any failure."""
        if self.connected:
            return True
        await self.disconnect(quiet=True)
        transport = self._config.transport
        try:
            settings, secrets = self.settings()
        except StdioRefused as exc:
            logger.error("MCP server '%s' refused: %s", self.name, exc)
            return False
        except (ValidationError, ValueError) as exc:
            logger.error("MCP server '%s' (%s) is not usable: %s", self.name, transport, exc)
            return False
        http_transport = self._http_transport()
        connection = McpConnection(
            settings,
            secrets=secrets,
            tokens=self._tokens if self.is_oauth else None,
            http_transport=http_transport,
        )
        try:
            await connection.connect()
        except McpAuthError as exc:
            self._auth_failed(exc.reason.value)
            logger.error(
                "MCP server '%s' (%s) connection failed: auth (%s)",
                self.name,
                transport,
                exc.reason.value,
            )
            return False
        except McpError as exc:
            self.last_failure = exc.failure.value
            logger.error(
                "MCP server '%s' (%s) connection failed: %s",
                self.name,
                transport,
                exc.failure.value,
            )
            return False
        except ConduitError as exc:
            logger.error("MCP server '%s' (%s) connection failed: %s", self.name, transport, exc)
            return False
        except Exception as exc:  # noqa: BLE001 - any failure is a failed connection
            logger.error(
                "MCP server '%s' (%s) connection failed: %s",
                self.name,
                transport,
                type(exc).__name__,
            )
            return False
        self._connection = connection
        self._watch = http_transport if isinstance(http_transport, _SessionWatch) else None
        self.last_failure = None
        if self.is_oauth and self._tokens is not None and hasattr(self._tokens, "last_failure"):
            self._tokens.last_failure = None
        logger.info("Connected to MCP server %s (%s)", self.name, transport)
        return True

    async def disconnect(self, *, quiet: bool = False) -> None:
        """Disconnect from the MCP server (conduit's close never raises)."""
        connection = self._connection
        self._connection = None
        self._watch = None
        if connection is not None:
            await connection.close()
        if not quiet:
            logger.info("Disconnected from MCP server %s", self.name)

    # -- Session recovery ------------------------------------------------------------

    def _gone(self, connection: McpConnection, watch: _SessionWatch | None) -> bool:
        """Whether ``connection``'s session has ended (its transport, or a 404 for it)."""
        return not connection.connected or (watch is not None and watch.gone)

    @contextlib.asynccontextmanager
    async def _use(self, connection: McpConnection) -> AsyncIterator[None]:
        """Count a listing or call on ``connection``; the last user closes it once retired.

        A session re-opened by one call is not closed under the others still waiting
        on it: their own POSTs decide whether they may retry.
        """
        self._users[connection] = self._users.get(connection, 0) + 1
        try:
            yield
        finally:
            left = self._users.pop(connection) - 1
            if left:
                self._users[connection] = left
            elif connection is not self._connection:
                await connection.close()

    async def _reopen(
        self, dead: McpConnection
    ) -> tuple[McpConnection, _SessionWatch | None] | None:
        """Open a new session in place of ``dead``, once for every caller that found it.

        The first caller re-opens with this client's own settings, credentials and
        token store; the others wait for it and use the session it opened. ``None``
        when the new session does not open (the client stays lost, so the next
        listing or call tries again), or when the connection was closed or replaced
        on purpose meanwhile (a settings change owns it then).
        """
        async with self._reopening:
            current = self._connection
            if current is not dead:
                if current is not None and current.connected:
                    return current, self._watch
                return None
            logger.warning("MCP server '%s' lost its session; opening a new one", self.name)
            dead_watch = self._watch
            self._connection = None
            self._watch = None
            if not dead.connected or dead not in self._users:
                await dead.close()
            if await self.connect() and self._connection is not None:
                return self._connection, self._watch
            if self._connection is None:
                self._connection, self._watch = dead, dead_watch
            return None

    async def _current(self) -> tuple[McpConnection, _SessionWatch | None] | None:
        """The open connection, re-opening a lost one first (nothing was sent on it)."""
        connection = self._connection
        if connection is None:
            return None
        if connection.connected:
            return connection, self._watch
        return await self._reopen(connection)

    # -- Tools ---------------------------------------------------------------------

    async def list_tools(self) -> list[dict[str, Any]]:
        """List tools available on this server.

        A listing that finds the session gone is retried once on a new session
        (listing runs nothing on the server).
        """
        current = await self._current()
        if current is None:
            return []
        connection, watch = current
        async with self._use(connection):
            try:
                tools = await connection.list_tools()
            except McpError as exc:
                if exc.failure not in _SESSION_FAILURES or not self._gone(connection, watch):
                    raise
                fresh = await self._reopen(connection)
                if fresh is None:
                    raise
                async with self._use(fresh[0]):
                    tools = await fresh[0].list_tools()
        return [
            {
                "name": tool.name,
                "description": tool.description,
                "inputSchema": tool.input_schema,
                "server": self.name,
            }
            for tool in tools
        ]

    async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Call a tool on this server; its result as text, unframed (see the module).

        A call the server cannot have run (see the module) is retried once on a
        new session; any other failure is returned, after re-opening a session
        that is gone so the next call can use it.
        """
        current = await self._current()
        if current is None:
            raise RuntimeError(f"Not connected to {self.name}")
        connection, watch = current
        ticket = watch.expect(tool_name, arguments) if watch is not None else None
        try:
            async with self._use(connection):
                outcome = await self._attempt(connection, tool_name, arguments)
                if isinstance(outcome, McpFailure) and outcome in _SESSION_FAILURES:
                    # Retry only on proof the server did not run this call's own POST.
                    not_run = ticket is not None and ticket.not_run()
                    if not_run or self._gone(connection, watch):
                        fresh = await self._reopen(connection)
                        if fresh is not None and not_run:
                            async with self._use(fresh[0]):
                                outcome = await self._attempt(fresh[0], tool_name, arguments)
        finally:
            if watch is not None and ticket is not None:
                watch.forget(ticket)
        if isinstance(outcome, McpFailure):
            raise RuntimeError(
                f"MCP server '{self.name}' could not complete the call ({outcome.value})"
            )
        return outcome

    async def _attempt(
        self, connection: McpConnection, tool_name: str, arguments: dict[str, Any]
    ) -> dict[str, Any] | McpFailure:
        """One call on ``connection``: its result, or conduit's failure class."""
        try:
            result = await connection.call_tool(tool_name, arguments)
        except McpAuthError as exc:
            self._auth_failed(exc.reason.value)
            return exc.failure
        except McpError as exc:
            return exc.failure
        return {
            "content": [{"type": "text", "text": result.text}],
            "isError": result.is_error,
        }


def _held(store: Any) -> bool:
    """Whether ``store`` (SPARK's token store) holds tokens; unknown stores count as yes."""
    signed_in = getattr(store, "signed_in", None)
    return bool(signed_in()) if callable(signed_in) else store is not None
