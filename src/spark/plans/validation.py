"""Validating a read of the plan documents before it replaces the last good copy (MP7).

All or nothing: both documents pass, or neither replaces anything. Beyond the
schema (:mod:`spark.plans.schema`) a read must:

* be this instance's client (``client_mismatch``);
* keep negotiated option ids apart from the catalogue's (``option_conflict``);
* stay within absolute bounds (``out_of_bounds``): input and output prices above
  zero and every price below 1,000 USD per million tokens, the margin 0 to 5, the
  buffer 0 to 1, the USD to AUD rate 0.5 to 5;
* price every model enabled on the managed connection exactly (``price_missing``);
* move no value beyond twice or half its last good value (``change_too_large``),
  unless the document's ``large_changes_confirmed`` is its own ``effective_from``.
  A value that was zero may take any value within bounds; one that becomes zero
  is a large change. The plan amount and top-ups are business, not rates, and are
  not compared.

Each refusal is a :class:`~spark.plans.schema.DocumentInvalid` naming a reason
code and the field, never a value.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from decimal import Decimal
from typing import Final

from spark.plans.pricing import price_key, resolve
from spark.plans.schema import (
    ClientDocument,
    DocumentInvalid,
    PriceEntry,
    RatesDocument,
)

__all__ = ["REASONS", "validate"]

#: Every reason code a read can be refused with (with the schema's and the reader's).
REASONS: Final = (
    "malformed",
    "schema_version",
    "kind",
    "schema",
    "client_mismatch",
    "option_conflict",
    "out_of_bounds",
    "price_missing",
    "change_too_large",
)

_PRICE_CEILING: Final = Decimal(1000)
_RATE_BOUNDS: Final = {
    "margin": (Decimal(0), Decimal(5)),
    "buffer": (Decimal(0), Decimal(1)),
    "usd_aud": (Decimal("0.5"), Decimal(5)),
}
_TOKEN_TYPES: Final = ("input", "output", "cache_read", "cache_write")


def _bounded(name: str, value: Decimal | None) -> None:
    if value is None:
        return
    low, high = _RATE_BOUNDS[name]
    if not low <= value <= high:
        raise DocumentInvalid("out_of_bounds", name)


def _price_bounds(prices: Iterable[PriceEntry], where: str) -> None:
    for entry in prices:
        for kind in _TOKEN_TYPES:
            value: Decimal = getattr(entry, kind)
            positive = kind in ("input", "output")
            if value >= _PRICE_CEILING or (value <= 0 if positive else value < 0):
                raise DocumentInvalid("out_of_bounds", f"{where}.{kind}")


def _pairs(
    new: Iterable[PriceEntry], old: Iterable[PriceEntry]
) -> Iterator[tuple[str, Decimal, Decimal]]:
    before = {entry.key: entry for entry in old}
    for entry in new:
        previous = before.get(entry.key)
        if previous is None:
            continue
        for kind in _TOKEN_TYPES:
            yield f"prices.{kind}", getattr(entry, kind), getattr(previous, kind)


def _within(name: str, new: Decimal | None, old: Decimal | None) -> None:
    if new is None or old is None or old == 0:
        return
    if new == 0 or new > old * 2 or new * 2 < old:
        raise DocumentInvalid("change_too_large", name)


def _confirmed(document: RatesDocument | ClientDocument) -> bool:
    return document.large_changes_confirmed == document.effective_from


def validate(
    rates: RatesDocument,
    client: ClientDocument,
    *,
    client_id: str,
    last_rates: RatesDocument | None,
    last_client: ClientDocument | None,
    enabled: Iterable[tuple[str, str]],
) -> None:
    """Refuse a read (:class:`DocumentInvalid`) unless both documents may be used.

    ``enabled`` is the (model id, Region) of each model enabled on the managed
    connection; ``last_rates`` and ``last_client`` the last good copies, if any.
    """
    if client.client_id != client_id:
        raise DocumentInvalid("client_mismatch")
    catalogue = {o.id for o in rates.catalogue.plans} | {o.id for o in rates.catalogue.top_ups}
    if any(o.id in catalogue for o in client.negotiated):
        raise DocumentInvalid("option_conflict")

    for name in _RATE_BOUNDS:
        _bounded(name, getattr(rates, name))
    _bounded("margin", client.overrides.margin)
    _bounded("buffer", client.overrides.buffer)
    _price_bounds(rates.prices, "prices")
    _price_bounds(client.overrides.prices, "overrides.prices")

    effective = resolve(rates, client)
    for model_id, region in enabled:
        if price_key(model_id, region) not in effective.prices:
            raise DocumentInvalid("price_missing")

    if last_rates is not None and not _confirmed(rates):
        for name in _RATE_BOUNDS:
            _within(name, getattr(rates, name), getattr(last_rates, name))
        for field, new, old in _pairs(rates.prices, last_rates.prices):
            _within(field, new, old)
    if last_client is not None and not _confirmed(client):
        before, after = last_client.overrides, client.overrides
        _within("overrides.margin", after.margin, before.margin)
        _within("overrides.buffer", after.buffer, before.buffer)
        for field, new_value, old_value in _pairs(after.prices, before.prices):
            _within(f"overrides.{field}", new_value, old_value)
