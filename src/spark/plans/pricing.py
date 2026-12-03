"""The cost of a call in plan currency, and a plan amount's AWS-cost equivalent (MP5).

A call on the managed Bedrock connection is priced from its four token counts::

    usd  = sum over input, output, cache read and cache write of
           tokens x USD price per million tokens / 1,000,000
    plan = usd x (1 + margin)                                  (a USD plan)
    plan = usd x (1 + margin) x usd_aud x (1 + buffer)         (an AUD plan)

The price is the one for the call's price key: the model's base id, the inference
profile type its id names (none: in-Region; ``global.``: global; any other profile
prefix such as ``au.``: geographic) and the connection's calling Region. A client's
overrides replace the shared margin, buffer or whole price entries
(:func:`resolve`).

Arithmetic is exact :class:`~decimal.Decimal` at 34 significant digits. The plan
cost is rounded once, half up, to six places and kept as whole micro-units of the
plan currency (:data:`spark.usage.credits.MICRO`); the USD cost is kept exactly,
and as micro-USD rounded the same way.

A call whose price key has no price is still priced, never refused: at the highest
price of each token type among the model's other entries, or, for a model the
document does not name, the highest of each type in the whole document. The cost
says so (``estimated``) and names the key that had no price.

:func:`aws_equivalent` is the inverse, a plan amount as the AWS USD cost it stands
for (spark-plans builds each client's Budget ceiling from it, MP15). It is
truncated to six places, so it never overstates the AWS figure.
"""

from __future__ import annotations

import decimal
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from typing import Any, Final, NamedTuple

from conduit.providers.bedrock.mapping import PROFILE_PREFIXES

from spark.plans.schema import (
    ClientDocument,
    Currency,
    PriceEntry,
    Profile,
    RatesDocument,
)
from spark.usage.credits import MICRO, TokenCounts

__all__ = [
    "PLACES",
    "EffectiveRates",
    "PlanCost",
    "PriceKey",
    "Prices",
    "aws_equivalent",
    "plan_amount",
    "price_call",
    "price_key",
    "resolve",
]

#: The precision of a plan cost: six places, kept as micro-units.
PLACES: Final = Decimal("0.000001")
_PRECISION: Final = 34
_PER: Final = Decimal(1_000_000)
_CURRENCIES: Final = ("AUD", "USD")


class PriceKey(NamedTuple):
    """What a price is for: a base model id, an inference profile type and a Region."""

    model: str
    profile: Profile
    region: str


@dataclass(frozen=True, slots=True)
class Prices:
    """USD per million tokens of each token type."""

    input: Decimal
    output: Decimal
    cache_read: Decimal
    cache_write: Decimal

    @classmethod
    def of(cls, entry: PriceEntry) -> Prices:
        return cls(entry.input, entry.output, entry.cache_read, entry.cache_write)

    @classmethod
    def highest(cls, prices: Iterable[Prices]) -> Prices:
        items = list(prices)
        return cls(
            max(p.input for p in items),
            max(p.output for p in items),
            max(p.cache_read for p in items),
            max(p.cache_write for p in items),
        )

    def usd(self, counts: TokenCounts) -> Decimal:
        """The exact USD cost of ``counts`` at these prices."""
        with decimal.localcontext(prec=_PRECISION):
            total = (
                counts.input_tokens * self.input
                + counts.output_tokens * self.output
                + counts.cache_read_tokens * self.cache_read
                + counts.cache_write_tokens * self.cache_write
            )
            return _plain(total / _PER)


def _plain(value: Decimal) -> Decimal:
    """``value`` without trailing zeros (one spelling per value), never in exponent form."""
    if value == value.to_integral_value():
        return value.quantize(Decimal(1))
    return value.normalize()


def _micro(amount: Decimal) -> int:
    return int((amount * MICRO).to_integral_value(rounding=ROUND_HALF_UP))


def price_key(model_id: str, region: str) -> PriceKey:
    """The price key of a call to ``model_id`` from the connection's ``region``."""
    if not region:
        raise ValueError("a price key needs the connection's Region")
    prefix, dot, rest = model_id.partition(".")
    if dot and prefix in PROFILE_PREFIXES:
        profile: Profile = "global" if prefix == "global" else "geographic"
        return PriceKey(rest, profile, region)
    return PriceKey(model_id, "in_region", region)


@dataclass(frozen=True, slots=True)
class EffectiveRates:
    """A client's rates with its overrides applied, and its plan: what a month is locked on."""

    client_id: str
    currency: Currency
    plan_amount: Decimal
    usd_aud: Decimal
    buffer: Decimal
    margin: Decimal
    prices: Mapping[PriceKey, Prices] = field(hash=False)
    rates_version: str = ""
    client_version: str = ""

    def factor(self, currency: str) -> Decimal:
        """What a USD cost is multiplied by to give an amount in ``currency``."""
        if currency not in _CURRENCIES:
            raise ValueError("a plan currency is AUD or USD")
        with decimal.localcontext(prec=_PRECISION):
            value = Decimal(1) + self.margin
            if currency == "AUD":
                value = value * self.usd_aud * (Decimal(1) + self.buffer)
            return _plain(value)

    def as_record(self) -> dict[str, Any]:
        """JSON-ready, with every number a decimal string (as the lock table keeps it)."""
        return {
            "client_id": self.client_id,
            "currency": self.currency,
            "plan_amount": str(self.plan_amount),
            "usd_aud": str(self.usd_aud),
            "buffer": str(self.buffer),
            "margin": str(self.margin),
            "rates_version": self.rates_version,
            "client_version": self.client_version,
            "prices": [
                {
                    "model": key.model,
                    "profile": key.profile,
                    "region": key.region,
                    "input": str(p.input),
                    "output": str(p.output),
                    "cache_read": str(p.cache_read),
                    "cache_write": str(p.cache_write),
                }
                for key, p in sorted(self.prices.items())
            ],
        }

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> EffectiveRates:
        """The rates :meth:`as_record` wrote."""
        prices: dict[PriceKey, Prices] = {}
        for item in record["prices"]:
            entry = PriceEntry.model_validate(item)
            prices[PriceKey(*entry.key)] = Prices.of(entry)  # type: ignore[arg-type]
        currency = str(record["currency"])
        if currency not in _CURRENCIES:
            raise ValueError("a plan currency is AUD or USD")
        return cls(
            client_id=str(record["client_id"]),
            currency="AUD" if currency == "AUD" else "USD",
            plan_amount=Decimal(str(record["plan_amount"])),
            usd_aud=Decimal(str(record["usd_aud"])),
            buffer=Decimal(str(record["buffer"])),
            margin=Decimal(str(record["margin"])),
            prices=prices,
            rates_version=str(record.get("rates_version", "")),
            client_version=str(record.get("client_version", "")),
        )

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, EffectiveRates):
            return NotImplemented
        return self.as_record() == other.as_record()

    def __hash__(self) -> int:  # pragma: no cover - not used as a key
        return hash((self.client_id, self.rates_version, self.client_version))


def resolve(
    rates: RatesDocument,
    client: ClientDocument,
    *,
    rates_version: str = "",
    client_version: str = "",
) -> EffectiveRates:
    """The client's effective rates: the shared document with the client's overrides."""
    prices: dict[PriceKey, Prices] = {}
    for entry in [*rates.prices, *client.overrides.prices]:
        prices[PriceKey(*entry.key)] = Prices.of(entry)  # type: ignore[arg-type]
    overrides = client.overrides
    return EffectiveRates(
        client_id=client.client_id,
        currency=client.plan.currency,
        plan_amount=client.plan.amount,
        usd_aud=rates.usd_aud,
        buffer=overrides.buffer if overrides.buffer is not None else rates.buffer,
        margin=overrides.margin if overrides.margin is not None else rates.margin,
        prices=prices,
        rates_version=rates_version,
        client_version=client_version,
    )


@dataclass(frozen=True, slots=True)
class PlanCost:
    """What one call cost in plan currency, and how it was priced."""

    currency: Currency
    #: The cost in plan currency, to six places, and as micro-units.
    amount: Decimal
    micro: int
    #: The exact USD cost, and as micro-USD.
    usd: Decimal
    usd_micro: int
    #: The call's price key, and the key it was priced at (None when estimated).
    key: PriceKey
    priced_as: PriceKey | None
    #: True when the key had no price and the highest applicable price was used.
    estimated: bool


def _prices_for(rates: EffectiveRates, key: PriceKey) -> tuple[Prices, bool]:
    exact = rates.prices.get(key)
    if exact is not None:
        return exact, False
    same_model = [p for k, p in rates.prices.items() if k.model == key.model]
    return Prices.highest(same_model or rates.prices.values()), True


def plan_amount(usd: Decimal, currency: str, rates: EffectiveRates) -> Decimal:
    """``usd`` in ``currency`` at ``rates``, rounded once, half up, to six places."""
    with decimal.localcontext(prec=_PRECISION):
        return (usd * rates.factor(currency)).quantize(PLACES, rounding=ROUND_HALF_UP)


def price_call(rates: EffectiveRates, counts: TokenCounts, model_id: str, region: str) -> PlanCost:
    """The cost of a call to ``model_id`` from ``region`` with ``counts``, in plan currency."""
    key = price_key(model_id, region)
    prices, estimated = _prices_for(rates, key)
    usd = prices.usd(counts)
    amount = plan_amount(usd, rates.currency, rates)
    return PlanCost(
        currency=rates.currency,
        amount=amount,
        micro=_micro(amount),
        usd=usd,
        usd_micro=_micro(usd),
        key=key,
        priced_as=None if estimated else key,
        estimated=estimated,
    )


def aws_equivalent(amount: Decimal, currency: str, rates: EffectiveRates) -> Decimal:
    """The AWS USD cost a plan ``amount`` in ``currency`` stands for, truncated to six places."""
    if amount < 0:
        raise ValueError("an amount cannot be negative")
    with decimal.localcontext(prec=_PRECISION):
        return (amount / rates.factor(currency)).quantize(PLACES, rounding=ROUND_DOWN)
