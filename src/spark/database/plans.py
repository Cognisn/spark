"""Managed plan records: last good documents, monthly locks, refresh state and reports.

Every function here is deliberately unscoped: the tables describe the instance's
one managed Bedrock connection and its client (Cognisn's plan for the whole
deployment), not any user's data. None is reachable from a request with user
input; :mod:`spark.plans` calls them with values it read from konfig or Secrets
Manager.

* ``plan_documents``: the last good copy of the shared rate document (``rates``)
  and the client document (``client``), each ``current`` or ``pending``.
* ``plan_month_locks``: what a plan month is billed on, written once.
* ``plan_state``: named values (the refresh-soon flag, read and failure markers).
* ``plan_reports``: a report's key and day, so a report is made once a day.

Times are ISO 8601 text in UTC; amounts and rates are decimal text.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

from spark.db.engine import Executor, Row

__all__ = [
    "DocumentKind",
    "LockRow",
    "Slot",
    "StoredDocument",
    "claim_report",
    "delete_document",
    "get_document",
    "get_lock",
    "get_state",
    "insert_lock",
    "promote_pending",
    "put_document",
    "set_state",
    "stamp",
]

DocumentKind = Literal["rates", "client"]
Slot = Literal["current", "pending"]


def stamp(when: datetime | None = None) -> str:
    """``when`` (now by default) as the ISO 8601 UTC text the tables keep."""
    moment = when if when is not None else datetime.now(UTC)
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


@dataclass(frozen=True)
class StoredDocument:
    """A last good document as stored (its text is never in the repr)."""

    kind: str
    slot: str
    client_id: str
    document: str = field(repr=False)
    version_id: str
    sha256: str
    effective_from: str
    read_at: str


@dataclass(frozen=True)
class LockRow:
    """One plan month's lock as stored."""

    client_id: str
    plan_month: str
    currency: str
    plan_amount: str
    rates: str = field(repr=False)
    rates_version: str
    client_version: str
    locked_at: str


_DOCUMENT = "kind, slot, client_id, document, version_id, sha256, effective_from, read_at"
_LOCK = (
    "client_id, plan_month, currency, plan_amount, rates, rates_version, client_version,"
    " locked_at"
)


def _document(row: Row) -> StoredDocument:
    return StoredDocument(
        kind=str(row["kind"]),
        slot=str(row["slot"]),
        client_id=str(row["client_id"]),
        document=str(row["document"]),
        version_id=str(row["version_id"]),
        sha256=str(row["sha256"]),
        effective_from=str(row["effective_from"]),
        read_at=str(row["read_at"]),
    )


async def get_document(db: Executor, kind: DocumentKind, slot: Slot) -> StoredDocument | None:
    """The stored ``kind`` document in ``slot``, or None (instance-wide, unscoped)."""
    row = await db.fetch_one(
        f"SELECT {_DOCUMENT} FROM plan_documents WHERE kind = ? AND slot = ?",
        (kind, slot),
    )
    return _document(row) if row is not None else None


async def put_document(
    db: Executor,
    kind: DocumentKind,
    slot: Slot,
    *,
    client_id: str,
    document: str,
    version_id: str,
    sha256: str,
    effective_from: str,
    read_at: str,
) -> None:
    """Store a validated document in ``slot``, replacing what was there (unscoped)."""
    await db.execute(
        f"""INSERT INTO plan_documents ({_DOCUMENT}) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (kind, slot) DO UPDATE SET
                client_id = excluded.client_id, document = excluded.document,
                version_id = excluded.version_id, sha256 = excluded.sha256,
                effective_from = excluded.effective_from, read_at = excluded.read_at""",
        (kind, slot, client_id, document, version_id, sha256, effective_from, read_at),
    )


async def delete_document(db: Executor, kind: DocumentKind, slot: Slot) -> None:
    """Remove the ``kind`` document in ``slot`` (unscoped)."""
    await db.execute("DELETE FROM plan_documents WHERE kind = ? AND slot = ?", (kind, slot))


async def promote_pending(db: Executor, kind: DocumentKind, today: str) -> bool:
    """Make the pending ``kind`` document current once ``today`` reaches its date.

    ``today`` is a ``YYYY-MM-DD`` date in Sydney. True when a copy was promoted.
    One transaction; instance-wide, unscoped.
    """
    async with db.transaction() as conn:
        row = await conn.fetch_one(
            f"SELECT {_DOCUMENT} FROM plan_documents WHERE kind = ? AND slot = 'pending'",
            (kind,),
        )
        if row is None or str(row["effective_from"]) > today:
            return False
        pending = _document(row)
        await put_document(
            conn,
            kind,
            "current",
            client_id=pending.client_id,
            document=pending.document,
            version_id=pending.version_id,
            sha256=pending.sha256,
            effective_from=pending.effective_from,
            read_at=pending.read_at,
        )
        await conn.execute(
            "DELETE FROM plan_documents WHERE kind = ? AND slot = 'pending'", (kind,)
        )
        return True


def _lock(row: Row) -> LockRow:
    return LockRow(
        client_id=str(row["client_id"]),
        plan_month=str(row["plan_month"]),
        currency=str(row["currency"]),
        plan_amount=str(row["plan_amount"]),
        rates=str(row["rates"]),
        rates_version=str(row["rates_version"]),
        client_version=str(row["client_version"]),
        locked_at=str(row["locked_at"]),
    )


async def get_lock(db: Executor, client_id: str, plan_month: str) -> LockRow | None:
    """The lock of ``client_id``'s ``plan_month``, or None (unscoped)."""
    row = await db.fetch_one(
        f"SELECT {_LOCK} FROM plan_month_locks WHERE client_id = ? AND plan_month = ?",
        (client_id, plan_month),
    )
    return _lock(row) if row is not None else None


async def insert_lock(
    db: Executor,
    *,
    client_id: str,
    plan_month: str,
    currency: str,
    plan_amount: str,
    rates: str,
    rates_version: str,
    client_version: str,
    locked_at: str,
) -> bool:
    """Lock a plan month; False when it was already locked (the first writer wins).

    Unscoped: the lock is the instance's, for its client.
    """
    written = await db.fetch_one(
        f"""INSERT INTO plan_month_locks ({_LOCK}) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (client_id, plan_month) DO NOTHING
            RETURNING plan_month""",
        (
            client_id,
            plan_month,
            currency,
            plan_amount,
            rates,
            rates_version,
            client_version,
            locked_at,
        ),
    )
    return written is not None


async def get_state(db: Executor, name: str) -> str | None:
    """A named plan state value, or None (unscoped)."""
    value = await db.fetch_value("SELECT value FROM plan_state WHERE name = ?", (name,))
    return None if value is None else str(value)


async def set_state(db: Executor, name: str, value: str | None, *, now: str | None = None) -> None:
    """Set (or, with None, clear) a named plan state value (unscoped)."""
    await db.execute(
        """INSERT INTO plan_state (name, value, updated_at) VALUES (?, ?, ?)
            ON CONFLICT (name) DO UPDATE SET
                value = excluded.value, updated_at = excluded.updated_at""",
        (name, value, now or stamp()),
    )


async def claim_report(db: Executor, report_key: str, day: str, *, now: str | None = None) -> bool:
    """True the first time ``report_key`` is claimed on ``day`` (unscoped)."""
    claimed = await db.fetch_one(
        """INSERT INTO plan_reports (report_key, day, reported_at) VALUES (?, ?, ?)
            ON CONFLICT (report_key, day) DO NOTHING
            RETURNING report_key""",
        (report_key, day, now or stamp()),
    )
    return claimed is not None
