"""Cognisn's default credit metering for the managed connection, from the rates (MP3).

When ``spark bootstrap`` makes the Amazon Bedrock connection managed and the client
has not saved metering for it yet, bootstrap reads the plan documents once and sets
the connection's credit weights and tier multipliers from Cognisn's prices, so a
credit on the managed connection tracks what the plan is charged. The client may
change all of it afterwards on the Connections page; bootstrap never writes over
what is saved.

From the prices of the connection's models in its Region (the curated models when
``bootstrap.bedrock.models`` lists them, else every price for that Region):

* the input weight is 1, and the output, cache read and cache write weights are the
  median ratio of each price to the input price, rounded half up to two places;
* the base rate stays 1,000 weighted tokens a credit;
* each curated model's tier follows its input price against the median model's:
  at least 1.5 times is ``higher``, at most two thirds is ``lower``, else
  ``standard``; each band's multiplier is the median ratio in it, rounded half up
  to two places (2 and 0.5 when the band is empty).

It runs once: a plan state value (:data:`DONE`) records that it was applied, or that
the client's own metering was found. If the documents cannot be read, the defaults
stay, a warning is logged, and the next bootstrap run tries again.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from statistics import median
from typing import Final, Literal

from spark.bootstrap.settings import BedrockSeed
from spark.connections.model import ConnectionModel, Tier
from spark.connections.store import DatabaseConnectionStore
from spark.database import connections as connections_repo
from spark.database import plans as plans_repo
from spark.db.engine import Executor
from spark.plans import schema
from spark.plans.pricing import EffectiveRates, Prices, price_key, resolve
from spark.plans.reader import PlanReader, SecretSource

__all__ = ["DONE", "Defaults", "Outcome", "apply_default_metering", "default_metering"]

logger = logging.getLogger(__name__)

#: The plan state value that records the defaults were dealt with.
DONE: Final = "bootstrap_default_metering"
_TWO_PLACES: Final = Decimal("0.01")
_HIGHER_FROM: Final = Decimal("1.5")
_LOWER_TO: Final = Decimal(2) / Decimal(3)
_DEFAULT_HIGHER: Final = Decimal(2)
_DEFAULT_LOWER: Final = Decimal("0.5")

#: ``applied`` (set now), ``kept`` (the client's own was found, or done before),
#: ``unavailable`` (the documents could not be read, or price none of the models).
Outcome = Literal["applied", "kept", "unavailable"]


@dataclass(frozen=True, slots=True)
class Defaults:
    """The metering bootstrap sets: weights, multipliers and each curated model's tier."""

    output_weight: Decimal
    cache_read_weight: Decimal
    cache_write_weight: Decimal
    higher_multiplier: Decimal
    lower_multiplier: Decimal
    tiers: dict[str, Tier] = field(default_factory=dict)
    input_weight: Decimal = Decimal(1)


def _two(value: Decimal) -> Decimal:
    return value.quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)


def _median(values: Iterable[Decimal]) -> Decimal:
    return Decimal(median(sorted(values)))


def default_metering(
    rates: EffectiveRates, models: Sequence[str] | None, region: str
) -> Defaults | None:
    """The defaults for a connection in ``region`` offering ``models`` (None: every model
    priced in that Region); None when none of them has a usable price."""
    priced: dict[str, Prices] = {}
    if models is None:
        for key, prices in rates.prices.items():
            if key.region == region and key.profile == "in_region":
                priced[key.model] = prices
    else:
        for model in models:
            found = rates.prices.get(price_key(model, region))
            if found is not None:
                priced[model] = found
    priced = {m: p for m, p in priced.items() if p.input > 0}
    if not priced:
        return None
    listed = list(priced.values())
    anchor = _median(p.input for p in listed)
    tiers: dict[str, Tier] = {}
    higher: list[Decimal] = []
    lower: list[Decimal] = []
    for model, p in priced.items():
        ratio = p.input / anchor
        if ratio >= _HIGHER_FROM:
            tiers[model] = "higher"
            higher.append(ratio)
        elif ratio <= _LOWER_TO:
            tiers[model] = "lower"
            lower.append(ratio)
        else:
            tiers[model] = "standard"
    return Defaults(
        output_weight=_two(_median(p.output / p.input for p in listed)),
        cache_read_weight=_two(_median(p.cache_read / p.input for p in listed)),
        cache_write_weight=_two(_median(p.cache_write / p.input for p in listed)),
        higher_multiplier=_two(_median(higher)) if higher else _DEFAULT_HIGHER,
        lower_multiplier=_two(_median(lower)) if lower else _DEFAULT_LOWER,
        tiers=tiers if models is not None else {},
    )


async def _stored_rates(database: Executor) -> EffectiveRates | None:
    rates = await plans_repo.get_document(database, "rates", "current")
    client = await plans_repo.get_document(database, "client", "current")
    if rates is None or client is None:
        return None
    return resolve(
        schema.parse_rates(rates.document),
        schema.parse_client(client.document),
        rates_version=rates.version_id,
        client_version=client.version_id,
    )


async def _metering_saved(database: Executor, connection_id: str) -> bool:
    found = await database.fetch_value(
        "SELECT 1 FROM connection_metering WHERE connection_id = ?", (connection_id,)
    )
    return found is not None


async def apply_default_metering(
    database: Executor,
    connection_id: str,
    seed: BedrockSeed,
    *,
    source: SecretSource | None = None,
) -> Outcome:
    """Set the managed connection's default metering once (see the module)."""
    if seed.plan is None:
        return "unavailable"
    if await plans_repo.get_state(database, DONE) is not None:
        return "kept"
    if await _metering_saved(database, connection_id):
        await plans_repo.set_state(database, DONE, "kept")
        return "kept"
    region = seed.region

    async def enabled() -> list[tuple[str, str]]:
        return [(m, region) for m in seed.models or ()]

    outcome = await PlanReader(seed.plan, source=source, enabled_models=enabled).refresh(database)
    rates = await _stored_rates(database)
    if rates is None:
        logger.warning(
            "The managed connection keeps the standard metering: the plan documents could not "
            "be read (%s); the next bootstrap run tries again",
            outcome.reason or "none stored",
        )
        return "unavailable"
    defaults = default_metering(rates, seed.models, region)
    if defaults is None:
        logger.warning(
            "The managed connection keeps the standard metering: no price for its models in %s",
            region,
        )
        return "unavailable"
    async with database.transaction() as conn:
        await connections_repo.save_metering(
            conn,
            connections_repo.Metering(
                connection_id,
                input_weight=float(defaults.input_weight),
                output_weight=float(defaults.output_weight),
                cache_read_weight=float(defaults.cache_read_weight),
                cache_write_weight=float(defaults.cache_write_weight),
                higher_multiplier=float(defaults.higher_multiplier),
                lower_multiplier=float(defaults.lower_multiplier),
            ),
        )
        store = DatabaseConnectionStore(conn)
        stored = {m.model_id: m for m in await store.list_models(connection_id)}
        for model_id, tier in sorted(defaults.tiers.items()):
            row = stored.get(model_id)
            if row is not None and row.tier != tier:
                await store.save_model(ConnectionModel(connection_id, model_id, row.enabled, tier))
        await plans_repo.set_state(conn, DONE, "applied")
    logger.info("Set the managed connection's default metering from the plan rates")
    return "applied"
