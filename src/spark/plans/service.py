"""The managed plan as the rest of SPARK sees it: locked rates, the plan, the cost of a call.

:class:`Plans` reads only SPARK's database: the last good documents the worker's
:class:`~spark.plans.reader.PlanReader` stored, and the monthly locks. Web replicas
never call Secrets Manager; they keep what they read for a minute.

* :meth:`Plans.locked_rates` gives the rates a plan month is billed on (MP7): the
  first call in a month writes its lock from the documents in force on its first
  day (a pending copy whose date has come counts), and every later call, in any
  process, reads that lock. The first writer wins.
* :meth:`Plans.plan_for` gives the month's plan amount and currency (locked) and its
  top-ups, read live from the client document.
* :meth:`Plans.cost_of` prices a finished call in plan currency
  (:func:`spark.plans.pricing.price_call`). A call with no exact price is priced at
  the highest applicable price and reported (``spark.plans.price_missing``, and a
  warning) once a day per price key; it is never refused.
* :meth:`Plans.current_options` lists the catalogue's plans and top-ups with the
  client's negotiated options, without the hidden ones.
* :meth:`Plans.refresh_soon` asks the worker to read the documents every few
  minutes for a while (a request pending, or the plan at 100%).
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final, Literal, Protocol

from spark.database import plans as repo
from spark.db.engine import Executor
from spark.identity import audit
from spark.plans import months, schema
from spark.plans.pricing import EffectiveRates, PlanCost, price_call, resolve
from spark.plans.schema import ClientDocument, Currency, DocumentInvalid, RatesDocument
from spark.usage.credits import TokenCounts

__all__ = [
    "REFRESH_SOON_REASON",
    "REFRESH_SOON_UNTIL",
    "CallRecord",
    "MonthPlan",
    "Option",
    "Plans",
    "PlansUnavailable",
]

logger = logging.getLogger(__name__)

REFRESH_SOON_UNTIL: Final = "refresh_soon_until"
REFRESH_SOON_REASON: Final = "refresh_soon_reason"
#: How long refresh_soon lasts when the caller names no end.
DEFAULT_SOON: Final = timedelta(hours=1)
CACHE_SECONDS: Final = 60.0


class PlansUnavailable(RuntimeError):
    """No usable plan documents have been read yet (the worker has not read them)."""


class CallRecord(Protocol):
    """What :meth:`Plans.cost_of` needs of a finished call (a ``UsageRecord`` has it)."""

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


@dataclass(frozen=True, slots=True)
class MonthPlan:
    """A plan month's amount (locked), its top-ups (live) and their total."""

    month: str
    currency: Currency
    amount: Decimal
    top_ups: tuple[schema.TopUp, ...]
    total: Decimal


@dataclass(frozen=True, slots=True)
class Option:
    """A plan or top-up a client administrator may ask for."""

    id: str
    kind: Literal["plan", "top_up"]
    name: str
    currency: Currency
    amount: Decimal
    negotiated: bool


@dataclass(frozen=True, slots=True)
class _Copies:
    rates_current: tuple[RatesDocument, str] | None
    rates_pending: tuple[RatesDocument, str] | None
    client_current: tuple[ClientDocument, str] | None
    client_pending: tuple[ClientDocument, str] | None


def _in_force(
    current: tuple[Any, str] | None, pending: tuple[Any, str] | None, day: str
) -> tuple[Any, str] | None:
    """The copy in force on ``day``: the latest effective on or before it, else the current."""
    dated = [c for c in (current, pending) if c is not None]
    eligible = [c for c in dated if c[0].effective_from.isoformat() <= day]
    if eligible:
        return max(eligible, key=lambda c: c[0].effective_from)
    return current


async def _stored(db: Executor, kind: repo.DocumentKind, slot: repo.Slot, parser: Any) -> Any:
    stored = await repo.get_document(db, kind, slot)
    if stored is None:
        return None
    try:
        return parser(stored.document), stored.version_id
    except DocumentInvalid:  # pragma: no cover - only validated copies are stored
        logger.error("A stored managed plan %s document no longer parses", kind)
        return None


class Plans:
    """The instance's managed plan, read from SPARK's database."""

    def __init__(
        self,
        db: Executor,
        client_id: str,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        cache_seconds: float = CACHE_SECONDS,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._db = db
        self._client_id = client_id
        self._clock = clock
        self._cache_seconds = cache_seconds
        self._monotonic = monotonic
        self._cached: tuple[float, _Copies] | None = None

    # -- months -------------------------------------------------------------------

    def plan_month(self, at: datetime | None = None) -> str:
        """The plan month (Sydney) of ``at``, now by default."""
        return months.plan_month(at if at is not None else self._clock())

    # -- documents ----------------------------------------------------------------

    async def _copies(self) -> _Copies:
        now = self._monotonic()
        if self._cached is not None and now - self._cached[0] < self._cache_seconds:
            return self._cached[1]
        copies = _Copies(
            await _stored(self._db, "rates", "current", schema.parse_rates),
            await _stored(self._db, "rates", "pending", schema.parse_rates),
            await _stored(self._db, "client", "current", schema.parse_client),
            await _stored(self._db, "client", "pending", schema.parse_client),
        )
        self._cached = (now, copies)
        return copies

    async def _documents_on(self, day: str) -> tuple[RatesDocument, str, ClientDocument, str]:
        copies = await self._copies()
        rates = _in_force(copies.rates_current, copies.rates_pending, day)
        client = _in_force(copies.client_current, copies.client_pending, day)
        if rates is None or client is None:
            raise PlansUnavailable("the managed plan documents have not been read yet")
        if client[0].client_id != self._client_id:
            raise PlansUnavailable("the stored client document is for another client")
        return rates[0], rates[1], client[0], client[1]

    # -- the lock -----------------------------------------------------------------

    async def locked_rates(self, month: str | None = None) -> EffectiveRates:
        """The rates ``month`` (this month by default) is billed on, locking it if needed."""
        current = self.plan_month()
        month = month or current
        months.first_day(month)
        row = await repo.get_lock(self._db, self._client_id, month)
        if row is None:
            if month > current:
                raise ValueError("a plan month is locked only once it has begun")
            rates, rates_version, client, client_version = await self._documents_on(
                months.first_day(month).isoformat()
            )
            effective = resolve(
                rates,
                client,
                rates_version=rates_version,
                client_version=client_version,
            )
            written = await repo.insert_lock(
                self._db,
                client_id=self._client_id,
                plan_month=month,
                currency=effective.currency,
                plan_amount=str(effective.plan_amount),
                rates=json.dumps(effective.as_record(), sort_keys=True),
                rates_version=rates_version,
                client_version=client_version,
                locked_at=repo.stamp(self._clock()),
            )
            if written:
                logger.info("Managed plan month %s locked", month)
            row = await repo.get_lock(self._db, self._client_id, month)
            if row is None:  # pragma: no cover - the insert above or another writer made it
                raise PlansUnavailable("the plan month could not be locked")
        return EffectiveRates.from_record(json.loads(row.rates))

    async def plan_for(self, month: str | None = None) -> MonthPlan:
        """``month``'s plan: the locked amount and currency, and the top-ups read live."""
        month = month or self.plan_month()
        locked = await self.locked_rates(month)
        _, _, client, _ = await self._documents_on(months.sydney_date(self._clock()).isoformat())
        top_ups = tuple(client.top_ups.get(month, ()))
        total = locked.plan_amount + sum((t.amount for t in top_ups), Decimal(0))
        return MonthPlan(
            month=month,
            currency=locked.currency,
            amount=locked.plan_amount,
            top_ups=top_ups,
            total=total,
        )

    # -- the cost of a call ---------------------------------------------------------

    async def cost_of(
        self, record: CallRecord, *, region: str, month: str | None = None
    ) -> PlanCost:
        """What a finished call on the managed connection (in ``region``) cost in plan currency."""
        month = month or self.plan_month()
        rates = await self.locked_rates(month)
        counts = TokenCounts(
            input_tokens=record.input_tokens,
            output_tokens=record.output_tokens,
            cache_read_tokens=record.cache_read_tokens,
            cache_write_tokens=record.cache_write_tokens,
        )
        cost = price_call(rates, counts, record.model_id, region)
        if cost.estimated:
            await self._report_missing(cost)
        return cost

    async def _report_missing(self, cost: PlanCost) -> None:
        key = ":".join(cost.key)
        day = months.sydney_date(self._clock()).isoformat()
        if not await repo.claim_report(self._db, f"price_missing:{key}", day):
            return
        logger.warning(
            "Managed plan call priced at the highest price: no price for %s (%s, %s)",
            cost.key.model,
            cost.key.profile,
            cost.key.region,
        )
        await audit.emit(
            audit.PLANS_PRICE_MISSING,
            "failure",
            resource_type="price_key",
            resource_id=key,
            details={"day": day},
        )

    # -- options --------------------------------------------------------------------

    async def current_options(self) -> list[Option]:
        """The catalogue's plans and top-ups, the client's negotiated ones, less the hidden."""
        rates, _, client, _ = await self._documents_on(
            months.sydney_date(self._clock()).isoformat()
        )
        hidden = set(client.hidden)
        options = [
            Option(o.id, "plan", o.name, o.currency, o.amount, False) for o in rates.catalogue.plans
        ]
        options += [
            Option(o.id, "top_up", o.id, o.currency, o.amount, False)
            for o in rates.catalogue.top_ups
        ]
        options = [o for o in options if o.id not in hidden]
        options += [
            Option(o.id, o.kind, o.name, o.currency, o.amount, True) for o in client.negotiated
        ]
        return options

    # -- refresh soon ---------------------------------------------------------------

    async def refresh_soon(self, reason: str, until: datetime | None = None) -> None:
        """Ask the worker to read the documents every few minutes until ``until``."""
        end = until if until is not None else self._clock() + DEFAULT_SOON
        await repo.set_state(self._db, REFRESH_SOON_UNTIL, repo.stamp(end))
        await repo.set_state(self._db, REFRESH_SOON_REASON, reason[:100])

    async def clear_refresh_soon(self) -> None:
        await repo.set_state(self._db, REFRESH_SOON_UNTIL, None)
        await repo.set_state(self._db, REFRESH_SOON_REASON, None)

    def forget(self) -> None:
        """Drop what was kept of the documents (the next call reads the database)."""
        self._cached = None
