"""The plan ledger: one row per model call on the managed connection (MP9).

Each call on the deployment's managed connection is written here with its usage row,
in one transaction (:func:`spark.usage.plan.record_call`), priced in the plan's
currency from the month's locked rates. ``call_id`` is conduit's id for the call
and the primary key, so a call is never counted twice. A call made while the plan
documents could not be read is ``unpriced`` and is priced later from its own token
counts (:func:`price`).

The ledger is instance-wide (the plan belongs to the client, not to a user) and
deliberately unscoped: only the usage sink, the plan stop in
:func:`spark.usage.budgets.check` and the administrators' plan view reach it.
Amounts are whole micro-units (millionths) of the plan currency and of US dollars,
so sums are exact on SQLite and PostgreSQL alike.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

from spark.db.engine import Executor, Row

__all__ = [
    "LedgerEntry",
    "Status",
    "exists",
    "insert",
    "month_used",
    "price",
    "unpriced",
    "unpriced_count",
]

Status = Literal["priced", "unpriced"]

_COLUMNS: Final = (
    "call_id, client_id, plan_month, connection_id, model_id, region, input_tokens,"
    " output_tokens, cache_read_tokens, cache_write_tokens, status, currency, amount_micro,"
    " usd_micro, priced_as, estimated, rates_version, client_version, created_at, priced_at"
)


@dataclass(frozen=True, slots=True)
class LedgerEntry:
    """One call on the managed connection, as the ledger keeps it."""

    call_id: str
    client_id: str
    plan_month: str
    connection_id: str
    model_id: str
    region: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    created_at: str
    status: Status = "unpriced"
    currency: str | None = None
    amount_micro: int | None = None
    usd_micro: int | None = None
    priced_as: str | None = None
    estimated: bool = False
    rates_version: str | None = None
    client_version: str | None = None
    priced_at: str | None = None


def _entry(row: Row) -> LedgerEntry:
    def text(name: str) -> str | None:
        value = row[name]
        return None if value is None else str(value)

    def number(name: str) -> int | None:
        value = row[name]
        return None if value is None else int(value)

    status: Status = "priced" if str(row["status"]) == "priced" else "unpriced"
    return LedgerEntry(
        call_id=str(row["call_id"]),
        client_id=str(row["client_id"]),
        plan_month=str(row["plan_month"]),
        connection_id=str(row["connection_id"]),
        model_id=str(row["model_id"]),
        region=str(row["region"]),
        input_tokens=int(row["input_tokens"]),
        output_tokens=int(row["output_tokens"]),
        cache_read_tokens=int(row["cache_read_tokens"]),
        cache_write_tokens=int(row["cache_write_tokens"]),
        created_at=str(row["created_at"]),
        status=status,
        currency=text("currency"),
        amount_micro=number("amount_micro"),
        usd_micro=number("usd_micro"),
        priced_as=text("priced_as"),
        estimated=bool(row["estimated"]),
        rates_version=text("rates_version"),
        client_version=text("client_version"),
        priced_at=text("priced_at"),
    )


async def exists(db: Executor, call_id: str) -> bool:
    """Whether the call is in the ledger already (unscoped: instance-wide)."""
    found = await db.fetch_value("SELECT 1 FROM plan_usage WHERE call_id = ?", (call_id,))
    return found is not None


async def insert(db: Executor, entry: LedgerEntry) -> bool:
    """Add a call; False (and nothing written) when its call id is there already."""
    written = await db.execute(
        f"INSERT INTO plan_usage ({_COLUMNS}) VALUES "
        "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (call_id) DO NOTHING",
        (
            entry.call_id,
            entry.client_id,
            entry.plan_month,
            entry.connection_id,
            entry.model_id,
            entry.region,
            entry.input_tokens,
            entry.output_tokens,
            entry.cache_read_tokens,
            entry.cache_write_tokens,
            entry.status,
            entry.currency,
            entry.amount_micro,
            entry.usd_micro,
            entry.priced_as,
            1 if entry.estimated else 0,
            entry.rates_version,
            entry.client_version,
            entry.created_at,
            entry.priced_at,
        ),
    )
    return written > 0


async def month_used(db: Executor, client_id: str, plan_month: str) -> int:
    """The priced calls of a client's plan month, in micro-units of its currency."""
    total = await db.fetch_value(
        "SELECT COALESCE(SUM(amount_micro), 0) FROM plan_usage"
        " WHERE client_id = ? AND plan_month = ? AND status = 'priced'",
        (client_id, plan_month),
    )
    return int(total or 0)


async def unpriced(db: Executor, plan_month: str) -> list[LedgerEntry]:
    """The month's calls still to be priced, oldest first."""
    rows = await db.fetch_all(
        f"SELECT {_COLUMNS} FROM plan_usage WHERE plan_month = ? AND status = 'unpriced'"
        " ORDER BY created_at, call_id",
        (plan_month,),
    )
    return [_entry(r) for r in rows]


async def unpriced_count(db: Executor, plan_month: str) -> int:
    count = await db.fetch_value(
        "SELECT COUNT(*) FROM plan_usage WHERE plan_month = ? AND status = 'unpriced'",
        (plan_month,),
    )
    return int(count or 0)


async def price(db: Executor, entry: LedgerEntry) -> bool:
    """Record the price of a call that was unpriced; False when it was priced already."""
    changed = await db.execute(
        "UPDATE plan_usage SET status = 'priced', client_id = ?, currency = ?, amount_micro = ?,"
        " usd_micro = ?, priced_as = ?, estimated = ?, rates_version = ?, client_version = ?,"
        " priced_at = ? WHERE call_id = ? AND status = 'unpriced'",
        (
            entry.client_id,
            entry.currency,
            entry.amount_micro,
            entry.usd_micro,
            entry.priced_as,
            1 if entry.estimated else 0,
            entry.rates_version,
            entry.client_version,
            entry.priced_at,
            entry.call_id,
        ),
    )
    return changed > 0
