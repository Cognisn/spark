"""Per-user MCP OAuth tokens (sealed) and pending per-user sign-ins.

Each row of ``mcp_user_tokens`` is one person's token set for one MCP server whose
sign-in mode is ``per_user``, sealed by :mod:`spark.mcp_integration.token_crypto`:
this module never sees a token, only the sealed values. Every function taking a
user guid reads and writes that user's row alone. ``version`` grows with every
write, so a writer that read version ``n`` replaces the row only if it is still
``n`` (:func:`replace_tokens`); a refresh lease (:func:`take_lease`) lets one
process at a time refresh a token set.

``mcp_sign_ins`` holds a per-user sign-in waiting for its callback, keyed by the
SHA-256 of its binding cookie's nonce, so a callback reaching another web replica
finds the replica that holds the sign-in. It holds no token, code or verifier.

Times are ISO 8601 text in UTC (:func:`stamp`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from spark.db.engine import Executor, Row

__all__ = [
    "PendingSignIn",
    "TokenRow",
    "TokenSummary",
    "claim_pending",
    "delete_pending",
    "delete_server_tokens",
    "delete_tokens",
    "delete_user_tokens",
    "finish_pending",
    "get_pending",
    "get_tokens",
    "key_ids",
    "list_token_owners",
    "put_pending",
    "put_tokens",
    "release_lease",
    "replace_tokens",
    "server_sign_ins",
    "stamp",
    "take_lease",
    "touch_tokens",
    "user_sign_ins",
]


def stamp(when: datetime | None = None) -> str:
    """``when`` (now by default) as the ISO 8601 UTC text the tables keep."""
    moment = when if when is not None else datetime.now(UTC)
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


@dataclass(frozen=True)
class TokenRow:
    """One sealed token set (no token in it)."""

    server_name: str
    user_guid: str
    key_id: str
    nonce: str
    ciphertext: str
    version: int
    expires_at: str | None
    refresh_lease_until: str | None
    refresh_lease_holder: str | None
    created_at: str
    refreshed_at: str
    last_used_at: str | None

    def __repr__(self) -> str:
        return (
            f"TokenRow({self.server_name!r}, {self.user_guid!r}, version={self.version}, "
            f"key_id={self.key_id!r})"
        )


@dataclass(frozen=True)
class TokenSummary:
    """What a status shows of one sign-in: never the sealed values."""

    server_name: str
    user_guid: str
    expires_at: str | None
    created_at: str
    refreshed_at: str
    last_used_at: str | None


@dataclass(frozen=True)
class PendingSignIn:
    binding: str
    server_name: str
    user_guid: str
    replica: str
    expires_at: str
    outcome: str | None
    reason: str | None


_COLUMNS = (
    "server_name, user_guid, key_id, nonce, ciphertext, version, expires_at,"
    " refresh_lease_until, refresh_lease_holder, created_at, refreshed_at, last_used_at"
)
_SUMMARY = "server_name, user_guid, expires_at, created_at, refreshed_at, last_used_at"


def _row(row: Row) -> TokenRow:
    return TokenRow(
        server_name=str(row["server_name"]),
        user_guid=str(row["user_guid"]),
        key_id=str(row["key_id"]),
        nonce=str(row["nonce"]),
        ciphertext=str(row["ciphertext"]),
        version=int(row["version"]),
        expires_at=row["expires_at"],
        refresh_lease_until=row["refresh_lease_until"],
        refresh_lease_holder=row["refresh_lease_holder"],
        created_at=str(row["created_at"]),
        refreshed_at=str(row["refreshed_at"]),
        last_used_at=row["last_used_at"],
    )


def _summary(row: Row) -> TokenSummary:
    return TokenSummary(
        server_name=str(row["server_name"]),
        user_guid=str(row["user_guid"]),
        expires_at=row["expires_at"],
        created_at=str(row["created_at"]),
        refreshed_at=str(row["refreshed_at"]),
        last_used_at=row["last_used_at"],
    )


# -- One user's token sets ------------------------------------------------------------------


async def get_tokens(db: Executor, user_guid: str, server: str) -> TokenRow | None:
    """``user_guid``'s sealed token set for ``server``, or ``None``."""
    row = await db.fetch_one(
        f"SELECT {_COLUMNS} FROM mcp_user_tokens WHERE user_guid = ? AND server_name = ?",
        (user_guid, server),
    )
    return _row(row) if row is not None else None


async def put_tokens(
    db: Executor,
    user_guid: str,
    server: str,
    *,
    key_id: str,
    nonce: str,
    ciphertext: str,
    expires_at: str | None,
    now: str | None = None,
) -> int:
    """Store a new sign-in's token set for ``user_guid``, replacing any held; its version.

    The last sign-in to finish wins. The lease is cleared.
    """
    when = now or stamp()
    version = await db.fetch_value(
        """INSERT INTO mcp_user_tokens
            (server_name, user_guid, key_id, nonce, ciphertext, version, expires_at,
             refresh_lease_until, refresh_lease_holder, created_at, refreshed_at, last_used_at)
            VALUES (?, ?, ?, ?, ?, 1, ?, NULL, NULL, ?, ?, NULL)
            ON CONFLICT (server_name, user_guid) DO UPDATE SET
                key_id = excluded.key_id, nonce = excluded.nonce,
                ciphertext = excluded.ciphertext,
                version = mcp_user_tokens.version + 1,
                expires_at = excluded.expires_at,
                refresh_lease_until = NULL, refresh_lease_holder = NULL,
                created_at = excluded.created_at, refreshed_at = excluded.refreshed_at
            RETURNING version""",
        (server, user_guid, key_id, nonce, ciphertext, expires_at, when, when),
    )
    return int(version)


async def replace_tokens(
    db: Executor,
    user_guid: str,
    server: str,
    *,
    expected_version: int,
    key_id: str,
    nonce: str,
    ciphertext: str,
    expires_at: str | None,
    now: str | None = None,
) -> int | None:
    """Replace ``user_guid``'s token set if it is still version ``expected_version``.

    The new version, or ``None`` when the row changed or was removed since it was
    read (a removed row is never recreated: the person signed out or was revoked).
    The lease is cleared.
    """
    when = now or stamp()
    version = await db.fetch_value(
        """UPDATE mcp_user_tokens SET key_id = ?, nonce = ?, ciphertext = ?,
                version = version + 1, expires_at = ?, refresh_lease_until = NULL,
                refresh_lease_holder = NULL, refreshed_at = ?
            WHERE user_guid = ? AND server_name = ? AND version = ?
            RETURNING version""",
        (
            key_id,
            nonce,
            ciphertext,
            expires_at,
            when,
            user_guid,
            server,
            expected_version,
        ),
    )
    return int(version) if version is not None else None


async def take_lease(
    db: Executor,
    user_guid: str,
    server: str,
    *,
    version: int,
    holder: str,
    until: str,
    now: str | None = None,
) -> bool:
    """Take the refresh lease of ``user_guid``'s version ``version`` until ``until``.

    True when this ``holder`` now holds it: no one held it, or it had lapsed, or it is
    already this holder's; False when the row moved on or another holder has it.
    """
    when = now or stamp()
    taken = await db.execute(
        """UPDATE mcp_user_tokens SET refresh_lease_until = ?, refresh_lease_holder = ?
            WHERE user_guid = ? AND server_name = ? AND version = ?
              AND (refresh_lease_until IS NULL OR refresh_lease_until < ?
                   OR refresh_lease_holder = ?)""",
        (until, holder, user_guid, server, version, when, holder),
    )
    return taken == 1


async def release_lease(db: Executor, user_guid: str, server: str, *, holder: str) -> None:
    """Give back ``holder``'s lease of ``user_guid``'s token set (if it still holds it)."""
    await db.execute(
        """UPDATE mcp_user_tokens SET refresh_lease_until = NULL, refresh_lease_holder = NULL
            WHERE user_guid = ? AND server_name = ? AND refresh_lease_holder = ?""",
        (user_guid, server, holder),
    )


async def touch_tokens(db: Executor, user_guid: str, server: str, now: str | None = None) -> None:
    """Note that ``user_guid`` used their sign-in to ``server`` now."""
    await db.execute(
        "UPDATE mcp_user_tokens SET last_used_at = ? WHERE user_guid = ? AND server_name = ?",
        (now or stamp(), user_guid, server),
    )


async def delete_tokens(
    db: Executor, user_guid: str, server: str, *, version: int | None = None
) -> bool:
    """Remove ``user_guid``'s token set for ``server`` (only version ``version``, if given)."""
    if version is None:
        removed = await db.execute(
            "DELETE FROM mcp_user_tokens WHERE user_guid = ? AND server_name = ?",
            (user_guid, server),
        )
    else:
        removed = await db.execute(
            "DELETE FROM mcp_user_tokens WHERE user_guid = ? AND server_name = ? AND version = ?",
            (user_guid, server, version),
        )
    return removed > 0


async def delete_user_tokens(db: Executor, user_guid: str) -> list[str]:
    """Remove every token set of ``user_guid``; the servers they were for."""
    rows = await db.fetch_all(
        "DELETE FROM mcp_user_tokens WHERE user_guid = ? RETURNING server_name",
        (user_guid,),
    )
    return sorted(str(r["server_name"]) for r in rows)


async def user_sign_ins(db: Executor, user_guid: str) -> list[TokenSummary]:
    """``user_guid``'s sign-ins, by server (no sealed value)."""
    rows = await db.fetch_all(
        f"SELECT {_SUMMARY} FROM mcp_user_tokens WHERE user_guid = ? ORDER BY server_name",
        (user_guid,),
    )
    return [_summary(r) for r in rows]


# -- The administrator's view and maintenance (deliberately not scoped by user) ---------------


async def server_sign_ins(db: Executor, server: str) -> list[TokenSummary]:
    """Who is signed in to ``server`` (no sealed value).

    Deliberately not scoped by user: the administrator's view of one server, reached
    only behind ``spark.settings.instance``.
    """
    rows = await db.fetch_all(
        f"SELECT {_SUMMARY} FROM mcp_user_tokens WHERE server_name = ? ORDER BY user_guid",
        (server,),
    )
    return [_summary(r) for r in rows]


async def delete_server_tokens(db: Executor, server: str) -> list[str]:
    """Remove every person's token set for ``server``; whose they were.

    Deliberately not scoped by user: the server was removed, switched to a shared
    sign-in, or now names another address, client or issuer.
    """
    rows = await db.fetch_all(
        "DELETE FROM mcp_user_tokens WHERE server_name = ? RETURNING user_guid",
        (server,),
    )
    return sorted(str(r["user_guid"]) for r in rows)


async def list_token_owners(db: Executor) -> list[tuple[str, str]]:
    """Every (server, user guid) holding a token set.

    Deliberately not scoped by user: the cleanup sweep's view, never reached from a
    request.
    """
    rows = await db.fetch_all(
        "SELECT server_name, user_guid FROM mcp_user_tokens ORDER BY server_name, user_guid"
    )
    return [(str(r["server_name"]), str(r["user_guid"])) for r in rows]


async def key_ids(db: Executor) -> set[str]:
    """The data keys rows are sealed with (deliberately not scoped by user: key rotation)."""
    rows = await db.fetch_all("SELECT DISTINCT key_id FROM mcp_user_tokens")
    return {str(r["key_id"]) for r in rows}


async def rows_sealed_with(db: Executor, key_id: str) -> list[TokenRow]:
    """Every row sealed with ``key_id`` (deliberately not scoped by user: key rotation)."""
    rows = await db.fetch_all(f"SELECT {_COLUMNS} FROM mcp_user_tokens WHERE key_id = ?", (key_id,))
    return [_row(r) for r in rows]


# -- Pending sign-ins -------------------------------------------------------------------------


def _pending(row: Row) -> PendingSignIn:
    return PendingSignIn(
        binding=str(row["binding"]),
        server_name=str(row["server_name"]),
        user_guid=str(row["user_guid"]),
        replica=str(row["replica"]),
        expires_at=str(row["expires_at"]),
        outcome=row["outcome"],
        reason=row["reason"],
    )


async def put_pending(
    db: Executor,
    user_guid: str,
    server: str,
    *,
    binding: str,
    replica: str,
    expires_at: str,
    now: str | None = None,
) -> None:
    """Record ``user_guid``'s pending sign-in to ``server``; an earlier one of theirs for
    the same server is replaced (it was cancelled), as are lapsed ones of anyone's."""
    when = now or stamp()
    async with db.transaction() as tx:
        await tx.execute(
            "DELETE FROM mcp_sign_ins WHERE (user_guid = ? AND server_name = ?) OR expires_at < ?",
            (user_guid, server, when),
        )
        await tx.execute(
            """INSERT INTO mcp_sign_ins
                (binding, server_name, user_guid, replica, expires_at, outcome, reason, created_at)
                VALUES (?, ?, ?, ?, ?, NULL, NULL, ?)""",
            (binding, server, user_guid, replica, expires_at, when),
        )


async def get_pending(db: Executor, binding: str) -> PendingSignIn | None:
    """The pending sign-in ``binding`` names (the cookie's digest is the only key)."""
    row = await db.fetch_one(
        "SELECT binding, server_name, user_guid, replica, expires_at, outcome, reason"
        " FROM mcp_sign_ins WHERE binding = ?",
        (binding,),
    )
    return _pending(row) if row is not None else None


async def claim_pending(db: Executor, binding: str, now: str | None = None) -> PendingSignIn | None:
    """The pending sign-in ``binding`` names, if not lapsed and not yet finished."""
    row = await db.fetch_one(
        "SELECT binding, server_name, user_guid, replica, expires_at, outcome, reason"
        " FROM mcp_sign_ins WHERE binding = ? AND outcome IS NULL AND expires_at >= ?",
        (binding, now or stamp()),
    )
    return _pending(row) if row is not None else None


async def finish_pending(db: Executor, binding: str, *, outcome: str, reason: str | None) -> None:
    """Record how the sign-in ``binding`` names ended, for the callback's replica."""
    await db.execute(
        "UPDATE mcp_sign_ins SET outcome = ?, reason = ? WHERE binding = ?",
        (outcome, reason, binding),
    )


async def delete_pending(db: Executor, binding: str) -> None:
    await db.execute("DELETE FROM mcp_sign_ins WHERE binding = ?", (binding,))
