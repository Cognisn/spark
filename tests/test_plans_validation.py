"""Validating a read before it replaces the last good copy (MP7)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from spark.plans import schema, validation
from spark.plans.schema import ClientDocument, DocumentInvalid, RatesDocument
from tests.plans_helpers import (
    CLIENT_ID,
    MODEL_A,
    MODEL_B,
    REGION,
    client_doc,
    price,
    rates_doc,
)


def r(**changes: Any) -> RatesDocument:
    return schema.parse_rates(json.dumps(rates_doc(**changes)))


def c(**changes: Any) -> ClientDocument:
    return schema.parse_client(json.dumps(client_doc(**changes)))


def check(
    rates: RatesDocument | None = None,
    client: ClientDocument | None = None,
    *,
    last_rates: RatesDocument | None = None,
    last_client: ClientDocument | None = None,
    enabled: list[tuple[str, str]] | None = None,
) -> None:
    validation.validate(
        rates or r(),
        client or c(),
        client_id=CLIENT_ID,
        last_rates=last_rates,
        last_client=last_client,
        enabled=enabled or [],
    )


def reason(**kwargs: Any) -> str:
    with pytest.raises(DocumentInvalid) as info:
        check(**kwargs)
    return info.value.reason


class TestAbsoluteBounds:
    def test_valid_documents_pass(self) -> None:
        check()

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("margin", "5.01"),
            ("buffer", "1.01"),
            ("usd_aud", "0.49"),
            ("usd_aud", "5.01"),
        ],
    )
    def test_rate_bounds(self, field: str, value: str) -> None:
        assert reason(rates=r(**{field: value})) == "out_of_bounds"

    @pytest.mark.parametrize(
        ("field", "value"), [("margin", "5"), ("buffer", "1"), ("usd_aud", "5")]
    )
    def test_the_bounds_are_inclusive(self, field: str, value: str) -> None:
        check(rates=r(**{field: value}))

    @pytest.mark.parametrize("field", ["input", "output"])
    def test_input_and_output_prices_are_positive(self, field: str) -> None:
        assert reason(rates=r(prices=[price(**{field: "0"})])) == "out_of_bounds"

    @pytest.mark.parametrize("field", ["cache_read", "cache_write"])
    def test_a_cache_price_may_be_zero(self, field: str) -> None:
        check(rates=r(prices=[price(**{field: "0"})]))

    def test_a_price_is_below_a_thousand_per_million(self) -> None:
        assert reason(rates=r(prices=[price(output="1000")])) == "out_of_bounds"
        check(rates=r(prices=[price(output="999.99")]))

    def test_client_overrides_are_bounded_too(self) -> None:
        assert reason(client=c(overrides={"margin": "6"})) == "out_of_bounds"
        assert reason(client=c(overrides={"buffer": "2"})) == "out_of_bounds"
        assert reason(client=c(overrides={"prices": [price(input="0")]})) == "out_of_bounds"


class TestTheClient:
    def test_the_document_must_be_this_instances_client(self) -> None:
        assert reason(client=c(client_id="c02")) == "client_mismatch"

    def test_a_negotiated_id_cannot_reuse_a_catalogue_id(self) -> None:
        negotiated = [
            {
                "id": "team-aud",
                "name": "Team",
                "kind": "plan",
                "currency": "AUD",
                "amount": "9",
            }
        ]
        assert reason(client=c(negotiated=negotiated)) == "option_conflict"


class TestEnabledModels:
    def test_every_enabled_model_has_an_exact_price(self) -> None:
        check(
            enabled=[
                (MODEL_A, REGION),
                ("au." + MODEL_A, REGION),
                ("global." + MODEL_A, REGION),
            ]
        )

    def test_a_missing_price_is_refused(self) -> None:
        assert reason(enabled=[("global." + MODEL_B, REGION)]) == "price_missing"
        assert reason(enabled=[(MODEL_A, "ap-southeast-4")]) == "price_missing"

    def test_an_override_can_supply_the_price(self) -> None:
        client = c(overrides={"prices": [price(MODEL_B, "global")]})
        check(client=client, enabled=[("global." + MODEL_B, REGION)])


class TestAgainstTheLastGoodCopy:
    def test_within_double_or_half_passes(self) -> None:
        last = r()
        check(rates=r(usd_aud="3", margin="0.1"), last_rates=last)
        check(rates=r(prices=[price(input="5"), rates_doc()["prices"][3]]), last_rates=last)

    @pytest.mark.parametrize(
        "changes",
        [
            {"usd_aud": "3.01"},
            {"usd_aud": "0.74"},
            {"margin": "0.41"},
            {"buffer": "0.024"},
            {"prices": [price(input="5.01")]},
            {"prices": [price(cache_read="0.12")]},
        ],
    )
    def test_far_outside_is_refused(self, changes: dict[str, Any]) -> None:
        assert reason(rates=r(**changes), last_rates=r()) == "change_too_large"

    def test_a_new_price_key_has_nothing_to_compare(self) -> None:
        check(
            rates=r(
                prices=[
                    *rates_doc()["prices"],
                    price(region="ap-southeast-4", input="99"),
                ]
            ),
            last_rates=r(),
        )

    def test_from_zero_any_value_within_bounds(self) -> None:
        check(rates=r(buffer="0.5"), last_rates=r(buffer="0"))

    def test_to_zero_is_a_large_change(self) -> None:
        assert reason(rates=r(buffer="0"), last_rates=r()) == "change_too_large"

    def test_confirmed_with_its_own_effective_date(self) -> None:
        bigger = r(
            usd_aud="4",
            effective_from="2026-06-01",
            large_changes_confirmed="2026-06-01",
        )
        check(rates=bigger, last_rates=r())

    def test_a_confirmation_for_another_date_does_not_count(self) -> None:
        stale = r(
            usd_aud="4",
            effective_from="2026-06-01",
            large_changes_confirmed="2026-01-01",
        )
        assert reason(rates=stale, last_rates=r()) == "change_too_large"

    def test_client_overrides_are_compared_with_the_last_client_copy(self) -> None:
        last = c(overrides={"margin": "0.1"})
        assert reason(client=c(overrides={"margin": "0.3"}), last_client=last) == "change_too_large"
        check(client=c(overrides={"margin": "0.15"}), last_client=last)

    def test_a_plan_change_is_not_bounded(self) -> None:
        check(client=c(plan={"currency": "AUD", "amount": "5000"}), last_client=c())
