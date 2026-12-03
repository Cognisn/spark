"""The plan meter: the managed connection's calls in plan currency, and its stop (MP4, MP9).

Beside the credit meter (the client's own, per user), a Cognisn-hosted instance has
one plan meter: every call on the deployment's managed connection (MP14,
``connections.managed``) is priced in the plan's currency from the month's locked
rates (:meth:`spark.plans.service.Plans.cost_of`) and written to the plan ledger
(:mod:`spark.database.plan_usage`) in the same transaction as its usage row
(:func:`record_call`, from the usage sink). Calls on any other connection, and every
call on an instance with no managed connection, are recorded exactly as before.

The plan month is the calendar month in Australia/Sydney (MP8), whatever the
credit allowances' UTC month. :func:`standing` gives the month's plan (the locked
amount and this month's top-ups), what has been used and what is left;
:func:`spark.usage.budgets.check` refuses a new request on the managed connection
at 100% (:class:`spark.usage.budgets.PlanExhausted`), so a turn already running
finishes and other connections keep working.

The plan's client is the client of the stored client document, which the worker's
reader wrote only after checking it against ``plans.client_id``. Until the documents
have been read the plan is unavailable: calls are written ``unpriced`` and priced
when the plan is next asked for, and new requests on the managed connection are
refused (fail closed).

A call Amazon Bedrock refuses because the provider has suspended the account's
access (MP15) is reported through :func:`suspended`, which asks the worker to read
the plan documents soon and audits it.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Final, Protocol

from spark.database import connections as connections_repo
from spark.database import plan_usage
from spark.database import plans as plans_repo
from spark.database import usage as usage_repo
from spark.db.engine import Executor
from spark.plans import months
from spark.plans.pricing import PriceKey
from spark.plans.reader import LAST_FAILURE, LAST_SUCCESS
from spark.plans.schema import TopUp
from spark.plans.service import Plans, PlansUnavailable

__all__ = [
    "MICRO",
    "SUSPENDED_EVERY",
    "CallRecord",
    "PlanStanding",
    "enabled_models",
    "install",
    "managed_connection",
    "plan_view",
    "record_call",
    "refresh_soon",
    "standing",
    "suspended",
]

logger = logging.getLogger(__name__)

MICRO: Final = Decimal(1_000_000)
#: How often one connection's suspension is reported (audit and refresh soon).
SUSPENDED_EVERY: Final = 300.0
_MONTHS: Final = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


class CallRecord(Protocol):
    """What the meter needs of a finished call (:class:`spark.connections.usage.UsageRecord`)."""

    @property
    def attribution(self) -> Any: ...
    @property
    def connection_id(self) -> str: ...
    @property
    def model_id(self) -> str: ...
    @property
    def input_tokens(self) -> int: ...
    @property
    def output_tokens(self) -> int: ...
    @property
    def cache_read_tokens(self) -> int: ...
    @property
    def cache_write_tokens(self) -> int: ...
    @property
    def call_id(self) -> str: ...


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(when: datetime) -> str:
    return when.astimezone(UTC).isoformat()


def _amount(value: Decimal) -> str:
    """An amount as people read it: to two places, with thousands separated."""
    return f"{value:,.2f}"


def _key_text(key: PriceKey | None) -> str | None:
    return None if key is None else f"{key.model}:{key.profile}:{key.region}"


# -- The managed connection -------------------------------------------------------------


async def managed_connection(
    db: Executor, connection_id: str | None
) -> connections_repo.ConnectionRow | None:
    """The connection, when it is the deployment's managed one (else None)."""
    if not connection_id:
        return None
    row = await connections_repo.get_connection(db, connection_id)
    return row if row is not None and row.managed else None


async def _the_managed(db: Executor) -> connections_repo.ConnectionRow | None:
    for row in await connections_repo.list_connections(db):
        if row.managed:
            return row
    return None


def _region(row: connections_repo.ConnectionRow) -> str:
    return str(row.settings.get("region") or "")


async def _client_id(db: Executor) -> str | None:
    stored = await plans_repo.get_document(db, "client", "current")
    return stored.client_id if stored is not None and stored.client_id else None


async def enabled_models(db: Executor) -> list[tuple[str, str]]:
    """The managed connection's enabled models with its Region (none when nothing is
    managed, or it is uncurated): what the plan reader checks every price for."""
    row = await _the_managed(db)
    if row is None:
        return []
    region = _region(row)
    models = await connections_repo.list_models(db, row.id)
    return [(m.model_id, region) for m in models if m.enabled]


# -- Recording a call -------------------------------------------------------------------


async def record_call(db: Executor, record: CallRecord, *, at: datetime | None = None) -> None:
    """Record a finished call: its usage row, and on the managed connection its ledger row
    in the same transaction (nothing at all when the call id is in the ledger already)."""
    a = record.attribution
    usage_args: dict[str, Any] = {
        "source": a.source,
        "action_id": a.action_id,
        "connection_id": record.connection_id,
        "cache_read_tokens": record.cache_read_tokens,
        "cache_write_tokens": record.cache_write_tokens,
    }
    row = await managed_connection(db, record.connection_id)
    if row is None:
        await usage_repo.record_usage(
            db,
            a.conversation_id,
            record.model_id,
            record.input_tokens,
            record.output_tokens,
            a.user_guid,
            at=at,
            **usage_args,
        )
        return
    when = at or _now()
    month = months.plan_month(when)
    region = _region(row)
    entry = plan_usage.LedgerEntry(
        call_id=record.call_id or f"spark-{uuid.uuid4().hex}",
        client_id="",
        plan_month=month,
        connection_id=row.id,
        model_id=record.model_id,
        region=region,
        input_tokens=record.input_tokens,
        output_tokens=record.output_tokens,
        cache_read_tokens=record.cache_read_tokens,
        cache_write_tokens=record.cache_write_tokens,
        created_at=_stamp(when),
    )
    entry = await _priced(db, entry, when) or entry
    async with db.transaction() as conn:
        if await plan_usage.exists(conn, entry.call_id):
            return
        await usage_repo.record_usage(
            conn,
            a.conversation_id,
            record.model_id,
            record.input_tokens,
            record.output_tokens,
            a.user_guid,
            at=when,
            **usage_args,
        )
        await plan_usage.insert(conn, entry)


async def _priced(
    db: Executor, entry: plan_usage.LedgerEntry, now: datetime
) -> plan_usage.LedgerEntry | None:
    """``entry`` priced from its month's locked rates; None while the plan is unavailable."""
    client_id = await _client_id(db)
    if client_id is None:
        return None
    plans = Plans(db, client_id, clock=lambda: now)
    try:
        cost = await plans.cost_of(entry, region=entry.region, month=entry.plan_month)
        rates = await plans.locked_rates(entry.plan_month)
    except (PlansUnavailable, ValueError) as exc:
        logger.warning("A managed plan call is recorded unpriced: %s", exc)
        return None
    return plan_usage.LedgerEntry(
        call_id=entry.call_id,
        client_id=client_id,
        plan_month=entry.plan_month,
        connection_id=entry.connection_id,
        model_id=entry.model_id,
        region=entry.region,
        input_tokens=entry.input_tokens,
        output_tokens=entry.output_tokens,
        cache_read_tokens=entry.cache_read_tokens,
        cache_write_tokens=entry.cache_write_tokens,
        created_at=entry.created_at,
        status="priced",
        currency=cost.currency,
        amount_micro=cost.micro,
        usd_micro=cost.usd_micro,
        priced_as=_key_text(cost.priced_as),
        estimated=cost.estimated,
        rates_version=rates.rates_version,
        client_version=rates.client_version,
        priced_at=_stamp(now),
    )


async def _price_unpriced(db: Executor, month: str, now: datetime) -> int:
    """Price the month's unpriced calls now that the plan can be read; how many remain."""
    left = 0
    for entry in await plan_usage.unpriced(db, month):
        priced = await _priced(db, entry, now)
        if priced is None:
            left += 1
        else:
            await plan_usage.price(db, priced)
    return left


# -- The standing and the stop --------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PlanStanding:
    """The managed plan this month: the plan, what was used, and whether it is available.

    ``available`` False means the plan documents have not been read: nothing can be
    priced and new requests are refused (fail closed).
    """

    connection_id: str
    connection: str
    month: str
    available: bool = True
    currency: str = ""
    amount: Decimal = Decimal(0)
    top_ups: tuple[TopUp, ...] = ()
    total: Decimal = Decimal(0)
    used: Decimal = Decimal(0)
    unpriced: int = 0

    @property
    def exhausted(self) -> bool:
        return not self.available or self.used >= self.total

    @property
    def state(self) -> str:
        if self.exhausted:
            return "exceeded"
        if self.used * 5 >= self.total * 4:
            return "warning"
        return "ok"

    @property
    def remaining(self) -> Decimal:
        return max(self.total - self.used, Decimal(0))

    @property
    def percent(self) -> float:
        if self.total <= 0:
            return 100.0
        return round(float(self.used * 100 / self.total), 1)

    @property
    def resets_at(self) -> datetime:
        """00:00 in Sydney on the first of the next plan month (as an aware UTC time)."""
        _, end = months.month_bounds(self.month)
        return end

    def refusal_message(self) -> str:
        """What a refused user sees: the connection, the use, and the reset in Sydney time."""
        name = self.connection or self.connection_id
        if not self.available:
            return f"Your provider's plan for {name} is not available yet; try again shortly."
        reset = months.sydney_date(self.resets_at)
        year, number = (int(p) for p in self.month.split("-"))
        return (
            f"Your organisation's plan for {name} is used up for {_MONTHS[number - 1]} {year} "
            f"({_amount(self.used)} of {_amount(self.total)} {self.currency}). New requests on "
            f"{name} are refused until it resets at 00:00 Sydney time on {reset.day} "
            f"{_MONTHS[reset.month - 1]} {reset.year}, or until your administrator arranges "
            "a top-up."
        )

    def as_dict(self) -> dict[str, Any]:
        """What a refused request's answer carries (amounts as decimal text)."""
        return {
            "kind": "plan",
            "period": self.month,
            "connection_id": self.connection_id,
            "connection": self.connection,
            "unit": self.currency,
            "available": self.available,
            "used": str(self.used),
            "limit": str(self.total),
            "remaining": str(self.remaining),
            "percent": self.percent,
            "state": self.state,
            "resets_at": self.resets_at.isoformat(),
        }


async def standing(
    db: Executor, connection_id: str | None, *, now: datetime | None = None
) -> PlanStanding | None:
    """The managed plan's standing this month when ``connection_id`` is the managed
    connection; None for any other connection (no plan applies)."""
    row = await managed_connection(db, connection_id)
    if row is None:
        return None
    when = now or _now()
    month = months.plan_month(when)
    unavailable = PlanStanding(row.id, row.name, month, available=False)
    client_id = await _client_id(db)
    if client_id is None:
        return unavailable
    plans = Plans(db, client_id, clock=lambda: when)
    try:
        plan = await plans.plan_for(month)
    except (PlansUnavailable, ValueError):
        return unavailable
    left = await _price_unpriced(db, month, when)
    used = Decimal(await plan_usage.month_used(db, client_id, month)) / MICRO
    return PlanStanding(
        connection_id=row.id,
        connection=row.name,
        month=month,
        currency=plan.currency,
        amount=plan.amount,
        top_ups=plan.top_ups,
        total=plan.total,
        used=used,
        unpriced=left,
    )


async def refresh_soon(db: Executor, reason: str) -> None:
    """Ask the worker to read the plan documents every few minutes for a while."""
    client_id = await _client_id(db)
    await Plans(db, client_id or "").refresh_soon(reason)


def _failure(marker: str | None) -> str | None:
    """The last failed read as ``kind: reason`` (never its detail)."""
    if not marker:
        return None
    kind, _, rest = marker.partition(":")
    reason = rest.partition(":")[0]
    return f"{kind}: {reason}" if reason else kind


async def plan_view(
    db: Executor, connection_id: str, *, now: datetime | None = None
) -> dict[str, Any] | None:
    """The administrators' plan view of the managed connection (None for another)."""
    found = await standing(db, connection_id, now=now)
    if found is None:
        return None
    client_id = await _client_id(db)
    lock = await plans_repo.get_lock(db, client_id, found.month) if client_id else None
    view = found.as_dict()
    view.update(
        {
            "amount": str(found.amount),
            "top_ups": [{"amount": str(t.amount), "reference": t.reference} for t in found.top_ups],
            "unpriced": found.unpriced,
            "resets_on": months.sydney_date(found.resets_at).isoformat(),
            "rates_locked_at": lock.locked_at if lock is not None else None,
            "last_read_at": await plans_repo.get_state(db, LAST_SUCCESS),
            "last_failure": _failure(await plans_repo.get_state(db, LAST_FAILURE)),
        }
    )
    return view


# -- Suspended by the provider ----------------------------------------------------------


class _Bridge(Protocol):
    def call(self, fn: Any, /, *args: Any, **kwargs: Any) -> Any: ...


_lock = threading.Lock()
_bridge: _Bridge | None = None
_reported: dict[str, float] = {}


def install(bridge: _Bridge | None) -> None:
    """The database bridge synchronous code reports a suspension through (start-up)."""
    global _bridge
    with _lock:
        _bridge = bridge
        _reported.clear()


async def _record_suspension(db: Executor, connection_id: str, model_id: str) -> None:
    from spark.identity import audit

    await refresh_soon(db, "suspended by provider")
    await audit.emit(
        audit.PLANS_SUSPENDED,
        "failure",
        resource_type="connection",
        resource_id=connection_id,
        details={"connection_id": connection_id, "model_id": model_id},
    )


def suspended(
    connection_id: str,
    model_id: str,
    *,
    monotonic: Callable[[], float] = time.monotonic,
) -> bool:
    """Report that the provider refused the managed connection (at most once every
    :data:`SUSPENDED_EVERY` seconds per connection); whether it was reported now."""
    now = monotonic()
    with _lock:
        bridge = _bridge
        last = _reported.get(connection_id)
        if last is not None and now - last < SUSPENDED_EVERY:
            return False
        _reported[connection_id] = now
    if bridge is None:
        return False
    try:
        bridge.call(_record_suspension, connection_id, model_id)
    except Exception:
        logger.error("Could not report the suspended managed connection", exc_info=True)
        return False
    return True
