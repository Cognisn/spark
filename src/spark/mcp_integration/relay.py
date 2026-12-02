"""Finishing a person's sign-in to a per-user MCP server on whichever replica the
browser comes back to.

A sign-in is started on one web replica: conduit's OAuth client waits there, in
memory, for the authorisation server's callback (:class:`~spark.mcp_integration.oauth.SignIns`).
Server mode runs several replicas without sticky sessions, so the browser may come
back to another one. Each pending per-user sign-in is therefore recorded in
``mcp_sign_ins`` (the digest of its binding cookie, the server, the person, the
replica that holds it, when it lapses; never a token, code or verifier), and a
callback that reaches another replica is handed on over PostgreSQL
``LISTEN``/``NOTIFY`` (channel :data:`CHANNEL`):

1. The callback's replica finds the binding cookie's row, and checks it is pending
   and unexpired.
2. It seals the callback address (which carries the code and the state) for that
   binding (:meth:`~spark.mcp_integration.token_crypto.TokenKeys.seal_text`, the
   binding bound in) and notifies ``{binding, sealed}``. Only the replica holding the
   sign-in can use it, with the verifier and state only it has; a replica that does
   not hold it ignores the message.
3. The holding replica completes the sign-in, stores the person's tokens and writes
   the outcome to the row; the callback's replica waits for it and shows it.

Each binding is used once: the holding replica removes its pending sign-in when it
takes the callback, and the row records the outcome. Personal mode and SQLite have
one process: the callback is always local and nothing is relayed.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from typing import TYPE_CHECKING, Any, Final

from spark.mcp_integration.oauth import Outcome, binding_cookies, binding_of

if TYPE_CHECKING:
    from spark.mcp_integration.manager import MCPManager

__all__ = [
    "CHANNEL",
    "SignInRelay",
    "complete_callback",
    "relay_for",
    "settle",
]

logger = logging.getLogger(__name__)

CHANNEL: Final = "spark_mcp_sign_in"
APPLICATION_NAME: Final = "spark-mcp-sign-in"
#: Seconds the callback's replica waits for the holding replica's outcome.
RELAY_WAIT: Final = 45.0
_POLL: Final = 0.25

Connect = Callable[[str], Awaitable[Any]]


async def _default_connect(url: str) -> Any:
    import psycopg

    return await psycopg.AsyncConnection.connect(
        url, autocommit=True, application_name=APPLICATION_NAME
    )


class SignInRelay:
    """This replica's end of the hand-on (see the module). Runs on the manager's loop."""

    def __init__(
        self,
        manager: MCPManager,
        *,
        listen_url: str | None,
        connect: Connect | None = None,
        reconnect_delay: float = 1.0,
        idle_timeout: float = 5.0,
    ) -> None:
        self.replica_id = uuid.uuid4().hex
        self._manager = manager
        self._listen_url = listen_url
        self._connect = connect or _default_connect
        self._reconnect_delay = reconnect_delay
        self._idle_timeout = idle_timeout
        self._task: asyncio.Task[None] | None = None
        self.listening = asyncio.Event()
        self._handling: set[asyncio.Task[None]] = set()

    @property
    def distributed(self) -> bool:
        return bool(self._listen_url)

    async def ensure_listening(self, wait: float = 5.0) -> None:
        """Listen for callbacks handed on to this replica (from the manager's loop)."""
        if not self.distributed:
            return
        if self._task is None or self._task.done():
            self.listening = asyncio.Event()
            self._task = asyncio.get_running_loop().create_task(
                self._run(), name="spark-mcp-sign-in-listener"
            )
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.listening.wait(), timeout=wait)

    async def _run(self) -> None:
        delay = self._reconnect_delay
        while True:
            try:
                conn = await self._connect(str(self._listen_url))
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - keep trying
                logger.warning("MCP sign-in listener cannot connect: %s", type(exc).__name__)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30.0)
                continue
            try:
                await conn.execute(f"LISTEN {CHANNEL}")
                self.listening.set()
                delay = self._reconnect_delay
                while True:
                    async for notify in conn.notifies(timeout=self._idle_timeout):
                        self._received(str(notify.payload))
                    await conn.execute("SELECT 1")
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - reconnect on any failure
                logger.warning("MCP sign-in listener lost its connection: %s", type(exc).__name__)
            finally:
                self.listening.clear()
                with contextlib.suppress(Exception):
                    await asyncio.shield(conn.close())
            await asyncio.sleep(delay)

    def _received(self, payload: str) -> None:
        try:
            message = json.loads(payload)
            binding = str(message["b"])
            sealed = str(message["s"])
        except (ValueError, KeyError, TypeError):
            return
        task = asyncio.get_running_loop().create_task(self._take(binding, sealed))
        self._handling.add(task)
        task.add_done_callback(self._handling.discard)

    async def _take(self, binding: str, sealed: str) -> None:
        """A callback handed on: complete it here if this replica holds the sign-in."""
        manager = self._manager
        if not manager.sign_ins.holds_binding(binding):
            return
        users = manager.user_stores()
        if users is None:
            return
        try:
            url = await asyncio.to_thread(users.keys.open_text, binding, sealed)
        except Exception:  # noqa: BLE001 - not sealed for this binding: ignored
            logger.warning("MCP sign-in hand-on refused: the callback did not open")
            return
        outcome = await manager.sign_ins.complete_binding(binding, url)
        await settle(manager, outcome, binding)

    async def hand_on(self, binding: str, url: str) -> None:
        """Send a callback to the replica holding ``binding``'s sign-in."""
        manager = self._manager
        users = manager.user_stores()
        database = manager.database()
        if users is None or database is None:
            raise RuntimeError("no database")
        sealed = await asyncio.to_thread(users.keys.seal_text, binding, url)
        payload = json.dumps({"b": binding, "s": sealed}, separators=(",", ":"))

        async def send() -> None:
            await database.execute("SELECT pg_notify(?, ?)", (CHANNEL, payload))

        from spark.mcp_integration.manager import run_on

        await run_on(database.loop, send())

    async def close(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        for handling in list(self._handling):
            handling.cancel()


def relay_for(manager: MCPManager) -> SignInRelay:
    """The manager's relay, made on first use: distributed on a PostgreSQL server."""
    relay = manager.relay
    if isinstance(relay, SignInRelay):
        return relay
    from spark.mode import Dialect

    state = manager.app_state
    settings = getattr(state, "database_settings", None) if state is not None else None
    url: str | None = None
    if settings is not None and settings.dialect is Dialect.POSTGRESQL and settings.url:
        url = str(settings.url)
    relay = SignInRelay(manager, listen_url=url)
    manager.relay = relay
    return relay


async def settle(manager: MCPManager, outcome: Outcome, binding: str | None) -> None:
    """After a per-user sign-in ended on this replica: record its outcome for the
    callback's replica, audit it and reconnect the person with their new tokens."""
    from spark.database import mcp_tokens as repo
    from spark.identity import audit

    users = manager.user_stores()
    if binding is not None and users is not None:
        try:
            await users.run(
                repo.finish_pending,
                binding,
                outcome="signed_in" if outcome.signed_in else "failed",
                reason=outcome.reason,
            )
        except Exception as exc:  # noqa: BLE001 - the callback's replica times out
            logger.warning("MCP sign-in outcome not recorded: %s", type(exc).__name__)
    if outcome.server is None or outcome.user_guid is None:
        return
    actor = dict(outcome.actor)
    actor.setdefault("user_guid", outcome.user_guid)
    audit.submit(
        audit.MCP_OAUTH_USER_SIGNED_IN,
        "success" if outcome.signed_in else "failure",
        resource_type="mcp_server",
        resource_id=outcome.server,
        details={"server": outcome.server, "reason": outcome.reason},
        **actor,
    )
    if outcome.signed_in:
        try:
            await manager.user_signed_in(outcome.server, outcome.user_guid)
        except Exception as exc:  # noqa: BLE001 - the next use connects
            logger.warning(
                "MCP server %s: no connection after sign-in (%s)",
                outcome.server,
                type(exc).__name__,
            )


async def complete_callback(
    manager: MCPManager,
    cookies: Mapping[str, str],
    url: str,
    *,
    wait: float = RELAY_WAIT,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[Outcome, list[str]]:
    """Complete the sign-in a callback's binding cookie names, here or on the replica
    that holds it. Returns the outcome and the binding cookies the response clears.

    A shared sign-in, and a per-user one this replica holds, complete here. A per-user
    one another replica holds is handed on (see the module) and its outcome awaited.
    """
    from spark.database import mcp_tokens as repo
    from spark.mcp_integration.manager import run_on

    found = binding_cookies(cookies)
    names = [name for name, _ in found]
    for _name, nonce in found:
        if not manager.sign_ins.holds(nonce):
            continue
        outcome = await run_on(manager.loop, manager.sign_ins.complete(nonce, url))
        if outcome.user_guid is not None:
            await run_on(manager.loop, settle(manager, outcome, binding_of(nonce)))
        return outcome, names
    users = manager.user_stores()
    if users is None:
        return Outcome(False, reason="unknown_sign_in"), names
    relay = relay_for(manager)
    for _name, nonce in found:
        binding = binding_of(nonce)
        pending = await users.run(repo.claim_pending, binding)
        if pending is None:
            continue
        if not relay.distributed or pending.replica == relay.replica_id:
            # Held here once, but no longer (lapsed or already used).
            return Outcome(False, server=pending.server_name, reason="expired"), names
        try:
            await relay.hand_on(binding, url)
        except Exception as exc:  # noqa: BLE001 - shown as a failed sign-in
            logger.warning("MCP sign-in not handed on: %s", type(exc).__name__)
            return Outcome(False, server=pending.server_name, reason="sign_in_failed"), names
        deadline = clock() + wait
        while clock() < deadline:
            await asyncio.sleep(_POLL)
            done = await users.run(repo.get_pending, binding)
            if done is None:
                break
            if done.outcome is not None:
                await users.run(repo.delete_pending, binding)
                return (
                    Outcome(
                        done.outcome == "signed_in",
                        server=done.server_name,
                        reason=done.reason,
                        user_guid=done.user_guid,
                    ),
                    names,
                )
        return Outcome(False, server=pending.server_name, reason="expired"), names
    return Outcome(False, reason="unknown_sign_in"), names
