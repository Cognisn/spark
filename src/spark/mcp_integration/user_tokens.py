"""conduit's token store for one person's sign-in to one MCP server (``per_user`` mode).

A server whose sign-in mode is ``per_user`` (server mode) is called by each person
with their own OAuth tokens. :class:`UserTokenStore` is conduit's ``TokenStore`` for
one (server, user):

* **The token key** (``mcp:<conduit name>``) is that person's row of
  ``mcp_user_tokens`` (:mod:`spark.database.mcp_tokens`), sealed with AES-256-GCM
  (:mod:`spark.mcp_integration.token_crypto`) for that server and user only. A row
  that does not open (moved, damaged, or its key gone) is removed and reads as not
  signed in.
* **The registration key** (``mcp:<conduit name>:client``) is the server's one
  dynamic client registration, shared by everyone who signs in to it and kept where
  the shared mode keeps it (the server's
  :class:`~spark.mcp_integration.oauth.SecretsTokenStore` in konfig's secrets store).
* **Refresh across processes.** Web replicas and ``spark worker`` may hold the same
  person's tokens. When a read finds the access token within conduit's refresh
  margin of its expiry, the reader takes the row's refresh lease
  (:func:`spark.database.mcp_tokens.take_lease`, compare-and-swap on the version);
  only the holder is given the tokens to refresh. Any other reader waits until the
  version moves (the holder stored new tokens) and is given those, so it does not
  refresh too; a lease whose holder went away lapses after :data:`LEASE_SECONDS`.
  A write replaces the row only on the version its task read, and never recreates a
  row removed meanwhile (sign-out or revocation wins); a sign-in, which read
  nothing, replaces whatever is there (the last sign-in to finish wins).
  conduit's own fallback (a refused refresh token whose row now holds another one
  uses that one) stays behind it.

There is one store object per (server, user) in a process (:class:`UserStores`), so
conduit's lock, which is per store object and key, gives one refresh per process.
Every database call is carried to the database's own loop; the secrets store's
calls run in a worker thread. No token is logged, and the repr names only the
server and the user guid.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
import weakref
from collections.abc import Awaitable, Callable, Coroutine
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Protocol, TypeVar

from conduit.core.backends import TokenSet, TokenStore

from spark.database import mcp_tokens as repo
from spark.mcp_integration.token_crypto import Sealed, TokenKeys, TokenSealError

__all__ = [
    "LEASE_SECONDS",
    "DatabaseRunner",
    "UserStores",
    "UserTokenStore",
    "rekey",
]

logger = logging.getLogger(__name__)

T = TypeVar("T")

#: How long a refresh lease is held before another process may take it.
LEASE_SECONDS: Final = 30.0
#: How long a reader waits for another process's refresh.
WAIT_SECONDS: Final = 30.0
_POLL_SECONDS: Final = 0.2
#: conduit's default refresh margin (``OAuthAuth.refresh_margin``).
REFRESH_MARGIN: Final = 60.0
_UNREAD: Final = object()


class DatabaseRunner(Protocol):
    """Runs a repository coroutine on the database's own loop and returns its result."""

    def __call__(
        self, fn: Callable[..., Coroutine[Any, Any, T]], /, *args: Any, **kw: Any
    ) -> Awaitable[T]: ...


def database_runner(database: Any) -> DatabaseRunner:
    """A :class:`DatabaseRunner` for SPARK's :class:`~spark.db.engine.Database`."""
    from spark.mcp_integration.manager import run_on

    async def run(fn: Callable[..., Coroutine[Any, Any, T]], /, *args: Any, **kw: Any) -> T:
        return await run_on(database.loop, fn(database, *args, **kw))

    return run


class UserTokenStore:
    """conduit's ``TokenStore`` for ``user_guid``'s sign-in to ``server`` (see the module).

    ``registration`` holds the server's shared dynamic registration. ``holder`` names
    this process for the refresh lease. ``last_failure`` is conduit's failure class
    from this person's last OAuth failure in this process, or ``None``.
    """

    def __init__(
        self,
        server: str,
        user_guid: str,
        *,
        run: DatabaseRunner,
        keys: TokenKeys,
        registration: TokenStore | None,
        holder: str,
        refresh_margin: float = REFRESH_MARGIN,
        lease_seconds: float = LEASE_SECONDS,
        wait_seconds: float = WAIT_SECONDS,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.server = server
        self.user_guid = user_guid
        self._run = run
        self._keys = keys
        self._registration = registration
        self._holder = f"{holder}:{uuid.uuid4().hex[:8]}"
        self._margin = refresh_margin
        self._lease = lease_seconds
        self._wait = wait_seconds
        self._clock = clock
        self.last_failure: str | None = None
        #: Whether tokens were held when this process last looked (no token read).
        self.held: bool | None = None
        self._seen: weakref.WeakKeyDictionary[Any, int | None] = weakref.WeakKeyDictionary()

    def __repr__(self) -> str:
        return f"UserTokenStore({self.server!r}, {self.user_guid!r})"

    @staticmethod
    def _is_registration(key: str) -> bool:
        return key.endswith(":client")

    def _task(self) -> Any:
        return asyncio.current_task()

    def _note(self, version: int | None) -> None:
        task = self._task()
        if task is not None:
            self._seen[task] = version

    def _read_version(self) -> Any:
        task = self._task()
        if task is None or task not in self._seen:
            return _UNREAD
        return self._seen[task]

    # -- Reading ------------------------------------------------------------------------

    async def _open(self, row: repo.TokenRow) -> TokenSet | None:
        sealed = Sealed(row.key_id, row.nonce, row.ciphertext)
        try:
            return await asyncio.to_thread(self._keys.open, self.server, self.user_guid, sealed)
        except TokenSealError:
            pass
        logger.warning(
            "MCP server %s: the sign-in of user %s does not open here; removed",
            self.server,
            self.user_guid,
        )
        await self._run(repo.delete_tokens, self.user_guid, self.server, version=row.version)
        return None

    def _due(self, tokens: TokenSet) -> bool:
        if tokens.expires_at is None or tokens.refresh_token is None:
            return False
        return tokens.expires_at - timedelta(seconds=self._margin) <= self._clock()

    async def _read(self) -> tuple[repo.TokenRow | None, TokenSet | None]:
        row = await self._run(repo.get_tokens, self.user_guid, self.server)
        if row is None:
            return None, None
        tokens = await self._open(row)
        return (row, tokens) if tokens is not None else (None, None)

    async def _await_refresh(
        self, row: repo.TokenRow
    ) -> tuple[repo.TokenRow | None, TokenSet | None]:
        """Wait for another process's refresh of ``row``: the new tokens, or the old ones
        once its lease lapses or the wait ends (conduit then refreshes itself)."""
        deadline = time.monotonic() + self._wait
        current: repo.TokenRow | None = row
        while time.monotonic() < deadline:
            await asyncio.sleep(_POLL_SECONDS)
            current = await self._run(repo.get_tokens, self.user_guid, self.server)
            if current is None or current.version != row.version:
                break
            if await self._run(
                repo.take_lease,
                self.user_guid,
                self.server,
                version=row.version,
                holder=self._holder,
                until=repo.stamp(self._clock() + timedelta(seconds=self._lease)),
                now=repo.stamp(self._clock()),
            ):
                break  # the other holder's lease lapsed: this process refreshes
        if current is None:
            return None, None
        tokens = await self._open(current)
        return (current, tokens) if tokens is not None else (None, None)

    async def get(self, key: str) -> TokenSet | None:
        if self._is_registration(key):
            return await self._registration.get(key) if self._registration is not None else None
        row, tokens = await self._read()
        if row is not None and tokens is not None and self._due(tokens):
            took = await self._run(
                repo.take_lease,
                self.user_guid,
                self.server,
                version=row.version,
                holder=self._holder,
                until=repo.stamp(self._clock() + timedelta(seconds=self._lease)),
                now=repo.stamp(self._clock()),
            )
            if not took:
                row, tokens = await self._await_refresh(row)
        self._note(row.version if row is not None else None)
        self.held = tokens is not None
        return tokens

    # -- Writing ------------------------------------------------------------------------

    async def put(self, key: str, tokens: TokenSet) -> None:
        if self._is_registration(key):
            if self._registration is not None:
                await self._registration.put(key, tokens)
            return
        sealed = await asyncio.to_thread(self._keys.seal, self.server, self.user_guid, tokens)
        expires = repo.stamp(tokens.expires_at) if tokens.expires_at is not None else None
        fields: dict[str, Any] = {
            "key_id": sealed.key_id,
            "nonce": sealed.nonce,
            "ciphertext": sealed.ciphertext,
            "expires_at": expires,
        }
        read = self._read_version()
        version: int | None
        if isinstance(read, int):
            version = await self._run(
                repo.replace_tokens,
                self.user_guid,
                self.server,
                expected_version=read,
                **fields,
            )
            if version is None:
                logger.info(
                    "MCP server %s: new tokens of user %s not kept: the sign-in changed or "
                    "was removed meanwhile",
                    self.server,
                    self.user_guid,
                )
                await self.release()
                return
        else:
            version = await self._run(repo.put_tokens, self.user_guid, self.server, **fields)
        self._note(version)
        self.held = True

    async def delete(self, key: str) -> None:
        if self._is_registration(key):
            if self._registration is not None:
                await self._registration.delete(key)
            return
        read = self._read_version()
        version = read if isinstance(read, int) else None
        await self._run(repo.delete_tokens, self.user_guid, self.server, version=version)
        self._note(None)
        self.held = False

    # -- SPARK's own questions ----------------------------------------------------------

    async def release(self) -> None:
        """Give back this process's refresh lease, if it holds one (a refresh failed)."""
        await self._run(repo.release_lease, self.user_guid, self.server, holder=self._holder)

    def signed_in(self) -> bool:
        """Whether tokens were held when this process last looked (reads no token)."""
        return bool(self.held)

    async def forget(self) -> None:
        """Remove this person's tokens for the server (sign-out, revocation)."""
        await self._run(repo.delete_tokens, self.user_guid, self.server)
        self.held = False
        self.last_failure = None


class UserStores:
    """The per-user token stores of a process, one per (server, user)."""

    def __init__(
        self,
        *,
        run: DatabaseRunner,
        keys: TokenKeys,
        registration: Callable[[str], TokenStore | None],
        holder: str | None = None,
        **options: Any,
    ) -> None:
        self._run = run
        self.keys = keys
        self._registration = registration
        self.holder = holder or uuid.uuid4().hex
        self._options = options
        self._stores: dict[tuple[str, str], UserTokenStore] = {}

    def __repr__(self) -> str:
        return f"UserStores(<{len(self._stores)} stores>)"

    @property
    def run(self) -> DatabaseRunner:
        return self._run

    def store(self, server: str, user_guid: str) -> UserTokenStore:
        found = self._stores.get((server, user_guid))
        if found is None:
            found = UserTokenStore(
                server,
                user_guid,
                run=self._run,
                keys=self.keys,
                registration=self._registration(server),
                holder=self.holder,
                **self._options,
            )
            self._stores[(server, user_guid)] = found
        return found

    def peek(self, server: str, user_guid: str) -> UserTokenStore | None:
        return self._stores.get((server, user_guid))

    def drop(self, server: str, user_guid: str | None = None) -> None:
        """Forget the store objects of ``server`` (one user's, or everyone's)."""
        for key in [k for k in self._stores if k[0] == server and user_guid in (None, k[1])]:
            del self._stores[key]


async def rekey(run: DatabaseRunner, keys: TokenKeys) -> dict[str, int]:
    """Seal every row again with the current key and retire the keys no row names.

    The current key is made first if there is none. Rows whose version moved while
    they were resealed are left for their own next write. Returns the counts
    ``resealed``, ``skipped`` and ``retired``.
    """
    current, _ = await asyncio.to_thread(keys.current)
    resealed = skipped = retired = 0
    for key_id in sorted(await run(repo.key_ids)):
        if key_id == current:
            continue
        for row in await run(repo.rows_sealed_with, key_id):
            sealed = Sealed(row.key_id, row.nonce, row.ciphertext)
            try:
                tokens = await asyncio.to_thread(keys.open, row.server_name, row.user_guid, sealed)
            except TokenSealError:
                skipped += 1
                continue
            fresh = await asyncio.to_thread(keys.seal, row.server_name, row.user_guid, tokens)
            done = await run(
                repo.replace_tokens,
                row.user_guid,
                row.server_name,
                expected_version=row.version,
                key_id=fresh.key_id,
                nonce=fresh.nonce,
                ciphertext=fresh.ciphertext,
                expires_at=row.expires_at,
            )
            if done is None:
                skipped += 1
            else:
                resealed += 1
    in_use = await run(repo.key_ids)
    for name in await asyncio.to_thread(_stored_key_ids, keys):
        if name != current and name not in in_use:
            await asyncio.to_thread(keys.retire, name)
            retired += 1
    logger.info(
        "MCP token keys: %d resealed, %d skipped, %d retired",
        resealed,
        skipped,
        retired,
    )
    return {"resealed": resealed, "skipped": skipped, "retired": retired}


def _stored_key_ids(keys: TokenKeys) -> list[str]:
    """The data key ids the secrets store lists (none when it cannot list)."""
    from spark.mcp_integration.token_crypto import CURRENT_KEY, KEY_PREFIX

    listing = getattr(keys._store, "list_keys", None)
    if not callable(listing):
        return []
    return [
        str(k)[len(KEY_PREFIX) :]
        for k in listing()
        if isinstance(k, str) and k.startswith(KEY_PREFIX) and k != CURRENT_KEY
    ]
