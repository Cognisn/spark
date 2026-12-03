"""The cost of a call in plan currency and its inverse (MP5): worked examples and properties."""

from __future__ import annotations

import json
import random
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import pytest

from spark.plans import pricing, schema
from spark.plans.pricing import EffectiveRates, PriceKey
from spark.usage.credits import TokenCounts
from tests.plans_helpers import MODEL_A, MODEL_B, REGION, client_doc, price, rates_doc

COUNTS = TokenCounts(
    input_tokens=1000, output_tokens=500, cache_read_tokens=2000, cache_write_tokens=400
)


def effective(
    rates: dict[str, Any] | None = None, client: dict[str, Any] | None = None
) -> EffectiveRates:
    return pricing.resolve(
        schema.parse_rates(json.dumps(rates or rates_doc())),
        schema.parse_client(json.dumps(client or client_doc())),
        rates_version="r1",
        client_version="c1",
    )


def usd_plan() -> dict[str, Any]:
    return client_doc(plan={"currency": "USD", "amount": "350"})


class TestPriceKey:
    def test_an_in_region_model(self) -> None:
        assert pricing.price_key(MODEL_A, REGION) == PriceKey(MODEL_A, "in_region", REGION)

    def test_a_geographic_profile(self) -> None:
        assert pricing.price_key("au." + MODEL_A, REGION) == PriceKey(MODEL_A, "geographic", REGION)
        assert pricing.price_key("apac." + MODEL_A, REGION).profile == "geographic"
        assert pricing.price_key("us-gov." + MODEL_A, "us-gov-west-1").profile == "geographic"

    def test_a_global_profile(self) -> None:
        assert pricing.price_key("global." + MODEL_A, REGION) == PriceKey(MODEL_A, "global", REGION)

    def test_a_dotted_model_id_that_is_not_a_profile(self) -> None:
        assert pricing.price_key("vendor.model-x", REGION) == PriceKey(
            "vendor.model-x", "in_region", REGION
        )

    def test_a_region_is_required(self) -> None:
        with pytest.raises(ValueError):
            pricing.price_key(MODEL_A, "")


class TestWorkedExamples:
    """usd = sum(tokens x price per million / 1,000,000); plan = usd x (1 + margin) [x usd_aud x (1 + buffer)]."""

    def test_in_region_on_a_usd_plan(self) -> None:
        # (1000 x 2.5 + 500 x 12.5 + 2000 x 0.25 + 400 x 3.125) / 1e6 = 0.0105 USD
        cost = pricing.price_call(effective(client=usd_plan()), COUNTS, MODEL_A, REGION)
        assert cost.usd == Decimal("0.0105")
        assert cost.usd_micro == 10500
        assert cost.currency == "USD"
        assert cost.amount == Decimal("0.012600")  # x 1.2
        assert cost.micro == 12600
        assert not cost.estimated
        assert cost.key == PriceKey(MODEL_A, "in_region", REGION)
        assert cost.priced_as == cost.key

    def test_in_region_on_an_aud_plan(self) -> None:
        cost = pricing.price_call(effective(), COUNTS, MODEL_A, REGION)
        assert cost.currency == "AUD"
        assert cost.amount == Decimal("0.019845")  # 0.0105 x 1.2 x 1.5 x 1.05
        assert cost.micro == 19845

    def test_geographic_on_an_aud_plan_rounds_half_up_once(self) -> None:
        # 0.011375 x 1.89 = 0.02149875, rounded once to 0.021499
        cost = pricing.price_call(effective(), COUNTS, "au." + MODEL_A, REGION)
        assert cost.usd == Decimal("0.011375")
        assert cost.amount == Decimal("0.021499")
        assert cost.key.profile == "geographic"

    def test_global_on_a_usd_plan(self) -> None:
        cost = pricing.price_call(effective(client=usd_plan()), COUNTS, "global." + MODEL_A, REGION)
        assert cost.usd == Decimal("0.01015")
        assert cost.micro == 12180

    def test_a_per_client_override_replaces_the_shared_values(self) -> None:
        client = client_doc(
            overrides={"margin": "0.1", "buffer": "0", "prices": [price(input="2")]}
        )
        rates = effective(client=client)
        assert rates.margin == Decimal("0.1")
        assert rates.buffer == Decimal(0)
        cost = pricing.price_call(rates, COUNTS, MODEL_A, REGION)
        assert cost.usd == Decimal("0.01")  # input at 2 instead of 2.5
        assert cost.amount == Decimal("0.016500")  # x 1.1 x 1.5 x 1
        # other keys keep the shared prices
        other = pricing.price_call(rates, COUNTS, "au." + MODEL_A, REGION)
        assert other.usd == Decimal("0.011375")

    def test_an_override_of_zero_margin_is_not_ignored(self) -> None:
        rates = effective(client=client_doc(overrides={"margin": "0"}))
        assert rates.margin == Decimal(0)

    def test_exactly_half_a_micro_unit_rounds_up(self) -> None:
        rates = effective(
            rates=rates_doc(margin="0", prices=[price(input="0.5")]), client=usd_plan()
        )
        cost = pricing.price_call(rates, TokenCounts(input_tokens=1), MODEL_A, REGION)
        assert cost.usd == Decimal("0.0000005")
        assert cost.micro == 1
        assert cost.usd_micro == 1

    def test_just_under_half_rounds_down(self) -> None:
        rates = effective(
            rates=rates_doc(margin="0", prices=[price(input="0.4999")]),
            client=usd_plan(),
        )
        cost = pricing.price_call(rates, TokenCounts(input_tokens=1), MODEL_A, REGION)
        assert cost.micro == 0

    def test_large_counts_stay_exact(self) -> None:
        big = TokenCounts(input_tokens=10**12, output_tokens=10**12 + 7)
        cost = pricing.price_call(effective(client=usd_plan()), big, MODEL_A, REGION)
        expected = (
            Decimal(10**12) * Decimal("2.5") + Decimal(10**12 + 7) * Decimal("12.5")
        ) / 10**6
        assert cost.usd == expected
        assert cost.amount == (expected * Decimal("1.2")).quantize(
            Decimal("0.000001"), rounding=ROUND_HALF_UP
        )


class TestMissingPrice:
    def test_a_known_model_in_an_unpriced_region_takes_its_highest_price(self) -> None:
        cost = pricing.price_call(effective(client=usd_plan()), COUNTS, "global." + MODEL_B, REGION)
        assert cost.estimated
        assert cost.key == PriceKey(MODEL_B, "global", REGION)
        assert cost.priced_as is None
        # MODEL_B has one entry: 0.8, 4, 0.08, 1
        assert cost.usd == Decimal("0.0002") * 4 + Decimal("0.002") + Decimal("0.00016") + Decimal(
            "0.0004"
        )

    def test_highest_is_per_token_type_across_the_models_entries(self) -> None:
        rates = effective(
            rates=rates_doc(
                prices=[
                    price(input="1", output="20"),
                    price(profile="global", input="3", output="5"),
                ]
            ),
            client=usd_plan(),
        )
        cost = pricing.price_call(
            rates,
            TokenCounts(input_tokens=10**6, output_tokens=10**6),
            "au." + MODEL_A,
            REGION,
        )
        assert cost.estimated
        assert cost.usd == Decimal(23)  # input 3 (global), output 20 (in-Region)

    def test_an_unknown_model_takes_the_highest_price_in_the_document(self) -> None:
        cost = pricing.price_call(
            effective(client=usd_plan()),
            TokenCounts(
                input_tokens=10**6,
                output_tokens=10**6,
                cache_read_tokens=10**6,
                cache_write_tokens=10**6,
            ),
            "example.model-c-v1:0",
            REGION,
        )
        assert cost.estimated
        # highest of each type: 2.75, 13.75, 0.25, 3.125
        assert cost.usd == Decimal("19.875")

    def test_an_override_price_counts_towards_the_highest(self) -> None:
        client = client_doc(
            plan={"currency": "USD", "amount": "1"},
            overrides={
                "prices": [
                    price(
                        MODEL_B,
                        input="9",
                        output="4",
                        cache_read="0.08",
                        cache_write="1",
                    )
                ]
            },
        )
        cost = pricing.price_call(
            effective(client=client),
            TokenCounts(input_tokens=10**6),
            "global." + MODEL_B,
            REGION,
        )
        assert cost.usd == Decimal(9)


class TestInverse:
    def test_a_usd_plan(self) -> None:
        rates = effective(client=usd_plan())
        assert pricing.aws_equivalent(Decimal(350), "USD", rates) == Decimal("291.666666")

    def test_an_aud_plan(self) -> None:
        # 500 / (1.2 x 1.5 x 1.05) = 264.5502645..., truncated
        assert pricing.aws_equivalent(Decimal(500), "AUD", effective()) == Decimal("264.550264")

    def test_it_never_rounds_up(self) -> None:
        # 2 / 3 = 0.666666666...: half up would give 0.666667
        rates = effective(rates=rates_doc(margin="2"), client=usd_plan())
        assert pricing.aws_equivalent(Decimal(2), "USD", rates) == Decimal("0.666666")

    def test_the_currency_is_aud_or_usd(self) -> None:
        with pytest.raises(ValueError):
            pricing.aws_equivalent(Decimal(1), "NZD", effective())

    def test_a_negative_amount_is_refused(self) -> None:
        with pytest.raises(ValueError):
            pricing.aws_equivalent(Decimal(-1), "AUD", effective())


def _random_rates(rng: random.Random) -> tuple[EffectiveRates, str]:
    def dec(low: int, high: int, places: int) -> str:
        return str(Decimal(rng.randint(low, high)) / Decimal(10**places))

    currency = rng.choice(["AUD", "USD"])
    doc = rates_doc(
        margin=dec(0, 5000, 3),
        buffer=dec(0, 1000, 3),
        usd_aud=dec(500, 5000, 3),
        prices=[
            price(
                input=dec(1, 10**6, 4),
                output=dec(1, 10**6, 4),
                cache_read=dec(0, 10**5, 4),
                cache_write=dec(0, 10**6, 4),
            )
        ],
    )
    client = client_doc(plan={"currency": currency, "amount": "100"})
    return effective(rates=doc, client=client), currency


class TestProperties:
    """Seeded random cases (no new dependency): the inverse of the cost is the cost."""

    MICRO = Decimal("0.000001")

    def test_cost_of_the_inverse_is_the_amount(self) -> None:
        rng = random.Random(20261203)
        for _ in range(3000):
            rates, currency = _random_rates(rng)
            amount = Decimal(rng.randint(0, 10**10)) / 10**6
            usd = pricing.aws_equivalent(amount, currency, rates)
            back = pricing.plan_amount(usd, currency, rates)
            factor = rates.factor(currency)
            # truncating the inverse never overstates; the error is bounded by the roundings
            assert back <= amount, (amount, usd, back)
            assert amount - back <= (factor + Decimal("0.5")) * self.MICRO, (
                amount,
                back,
                factor,
            )

    def test_inverse_of_the_cost_is_the_usd_cost(self) -> None:
        rng = random.Random(3122026)
        for _ in range(3000):
            rates, currency = _random_rates(rng)
            counts = TokenCounts(
                input_tokens=rng.randint(0, 10**7),
                output_tokens=rng.randint(0, 10**6),
                cache_read_tokens=rng.randint(0, 10**7),
                cache_write_tokens=rng.randint(0, 10**6),
            )
            cost = pricing.price_call(rates, counts, MODEL_A, REGION)
            usd = pricing.aws_equivalent(cost.amount, currency, rates)
            factor = rates.factor(currency)
            bound = (Decimal("0.5") / factor + 1) * self.MICRO
            assert abs(usd - cost.usd) <= bound, (cost.usd, usd, factor)

    def test_the_factor(self) -> None:
        rates = effective()
        assert rates.factor("USD") == Decimal("1.2")
        assert rates.factor("AUD") == Decimal("1.89")


class TestRecord:
    def test_effective_rates_round_trip_as_json(self) -> None:
        rates = effective(client=client_doc(overrides={"prices": [price(input="2")]}))
        record = rates.as_record()
        json.dumps(record)  # JSON-ready
        assert record["margin"] == "0.2"
        again = EffectiveRates.from_record(record)
        assert again == rates
        assert pricing.price_call(again, COUNTS, MODEL_A, REGION) == pricing.price_call(
            rates, COUNTS, MODEL_A, REGION
        )

    def test_the_plan_and_versions_are_held(self) -> None:
        rates = effective()
        assert rates.currency == "AUD"
        assert rates.plan_amount == Decimal(500)
        assert rates.rates_version == "r1"
        assert rates.client_version == "c1"
        assert rates.client_id == "c01"


class TestTheDocumentedExample:
    """docs/managed-plans-rates.md, "A worked example"."""

    def test_geographic_on_both_plans(self) -> None:
        aud = pricing.price_call(effective(), COUNTS, "au." + MODEL_A, REGION)
        usd = pricing.price_call(effective(client=usd_plan()), COUNTS, "au." + MODEL_A, REGION)
        assert (aud.usd, aud.amount) == (Decimal("0.011375"), Decimal("0.021499"))
        assert usd.amount == Decimal("0.013650")
        assert pricing.aws_equivalent(Decimal(500), "AUD", effective()) == Decimal("264.550264")
