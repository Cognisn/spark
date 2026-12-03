"""The managed plan document schemas (MP5, MP6, MP20): versions, decimal strings, keys."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from spark.plans import schema
from spark.plans.schema import ClientDocument, DocumentInvalid, RatesDocument
from tests.plans_helpers import MODEL_A, client_doc, price, rates_doc

ROOT = Path(__file__).resolve().parents[1]


class TestRatesDocument:
    def test_a_valid_document_parses_to_decimals(self) -> None:
        doc = schema.parse_rates(json.dumps(rates_doc()))
        assert isinstance(doc, RatesDocument)
        assert doc.usd_aud == Decimal("1.5")
        assert doc.margin == Decimal("0.2")
        assert doc.effective_from == date(2026, 1, 1)
        first = doc.prices[0]
        assert first.input == Decimal("2.5")
        assert isinstance(first.cache_write, Decimal)

    @pytest.mark.parametrize("version", [0, 2, "1", None])
    def test_another_schema_version_is_refused(self, version: object) -> None:
        with pytest.raises(DocumentInvalid) as info:
            schema.parse_rates(json.dumps(rates_doc(schema_version=version)))
        assert info.value.reason == "schema_version"

    def test_a_missing_schema_version_is_refused(self) -> None:
        doc = rates_doc()
        del doc["schema_version"]
        with pytest.raises(DocumentInvalid) as info:
            schema.parse_rates(json.dumps(doc))
        assert info.value.reason == "schema_version"

    def test_the_kind_must_match(self) -> None:
        with pytest.raises(DocumentInvalid) as info:
            schema.parse_rates(json.dumps(client_doc()))
        assert info.value.reason == "kind"

    @pytest.mark.parametrize("value", [1.5, 2, "1,5", "-1", "1e3", " 1.5", "NaN", ""])
    def test_money_must_be_a_plain_decimal_string(self, value: object) -> None:
        with pytest.raises(DocumentInvalid) as info:
            schema.parse_rates(json.dumps(rates_doc(usd_aud=value)))
        assert info.value.reason == "schema"

    def test_unknown_fields_are_refused(self) -> None:
        with pytest.raises(DocumentInvalid):
            schema.parse_rates(json.dumps(rates_doc(extra="x")))

    def test_profile_is_one_of_three(self) -> None:
        doc = rates_doc(prices=[price(profile="cross_region")])
        with pytest.raises(DocumentInvalid):
            schema.parse_rates(json.dumps(doc))

    def test_a_model_is_a_base_id_never_a_profile_id(self) -> None:
        doc = rates_doc(prices=[price("au." + MODEL_A)])
        with pytest.raises(DocumentInvalid):
            schema.parse_rates(json.dumps(doc))

    def test_a_region_is_an_aws_region_code(self) -> None:
        with pytest.raises(DocumentInvalid):
            schema.parse_rates(json.dumps(rates_doc(prices=[price(region="Sydney")])))

    def test_price_keys_are_unique(self) -> None:
        doc = rates_doc(prices=[price(), price(input="9")])
        with pytest.raises(DocumentInvalid) as info:
            schema.parse_rates(json.dumps(doc))
        assert info.value.reason == "schema"

    def test_at_least_one_price(self) -> None:
        with pytest.raises(DocumentInvalid):
            schema.parse_rates(json.dumps(rates_doc(prices=[])))

    def test_catalogue_ids_are_unique_across_plans_and_top_ups(self) -> None:
        doc = rates_doc()
        doc["catalogue"]["top_ups"].append({"id": "team-aud", "currency": "AUD", "amount": "5"})
        with pytest.raises(DocumentInvalid):
            schema.parse_rates(json.dumps(doc))

    def test_currency_is_aud_or_usd(self) -> None:
        doc = rates_doc()
        doc["catalogue"]["plans"][0]["currency"] = "NZD"
        with pytest.raises(DocumentInvalid):
            schema.parse_rates(json.dumps(doc))

    def test_malformed_json(self) -> None:
        with pytest.raises(DocumentInvalid) as info:
            schema.parse_rates("{not json")
        assert info.value.reason == "malformed"

    def test_a_document_must_be_an_object(self) -> None:
        with pytest.raises(DocumentInvalid) as info:
            schema.parse_rates("[1, 2]")
        assert info.value.reason == "malformed"

    def test_the_error_never_carries_a_value(self) -> None:
        with pytest.raises(DocumentInvalid) as info:
            schema.parse_rates(json.dumps(rates_doc(usd_aud="987654.321x")))
        assert "987654" not in str(info.value)
        assert "987654" not in repr(info.value)

    def test_large_changes_confirmed_is_an_optional_date(self) -> None:
        doc = schema.parse_rates(json.dumps(rates_doc(large_changes_confirmed="2026-01-01")))
        assert doc.large_changes_confirmed == date(2026, 1, 1)
        assert schema.parse_rates(json.dumps(rates_doc())).large_changes_confirmed is None


class TestClientDocument:
    def test_a_valid_document(self) -> None:
        doc = schema.parse_client(
            json.dumps(
                client_doc(
                    top_ups={"2026-03": [{"amount": "100", "reference": "PR-12"}]},
                    negotiated=[
                        {
                            "id": "c01-special",
                            "name": "Special",
                            "kind": "plan",
                            "currency": "AUD",
                            "amount": "750",
                        }
                    ],
                    hidden=["team-aud"],
                    overrides={
                        "margin": "0.1",
                        "buffer": "0",
                        "prices": [price(input="2")],
                    },
                )
            )
        )
        assert isinstance(doc, ClientDocument)
        assert doc.plan.amount == Decimal(500)
        assert doc.plan.currency == "AUD"
        assert doc.top_ups["2026-03"][0].amount == Decimal(100)
        assert doc.overrides.margin == Decimal("0.1")
        assert doc.overrides.buffer == Decimal(0)
        assert doc.overrides.prices[0].input == Decimal(2)

    def test_overrides_are_optional(self) -> None:
        doc = schema.parse_client(json.dumps(client_doc()))
        assert doc.overrides.margin is None
        assert doc.overrides.buffer is None
        assert doc.overrides.prices == []

    def test_top_up_months_are_yyyy_mm(self) -> None:
        bad = client_doc(top_ups={"2026-3": [{"amount": "1", "reference": "x"}]})
        with pytest.raises(DocumentInvalid):
            schema.parse_client(json.dumps(bad))

    def test_the_kind_must_match(self) -> None:
        with pytest.raises(DocumentInvalid) as info:
            schema.parse_client(json.dumps(rates_doc()))
        assert info.value.reason == "kind"

    def test_schema_version_checked(self) -> None:
        with pytest.raises(DocumentInvalid) as info:
            schema.parse_client(json.dumps(client_doc(schema_version=2)))
        assert info.value.reason == "schema_version"

    def test_plan_amount_is_positive(self) -> None:
        with pytest.raises(DocumentInvalid):
            schema.parse_client(json.dumps(client_doc(plan={"currency": "AUD", "amount": "0"})))


class TestExportedSchemas:
    @pytest.mark.parametrize(
        ("name", "model"),
        [
            ("spark-plans-rates.v1.json", RatesDocument),
            ("spark-plans-client.v1.json", ClientDocument),
        ],
    )
    def test_the_committed_files_match_the_models(self, name: str, model: type) -> None:
        path = ROOT / "docs" / "schemas" / name
        committed = json.loads(path.read_text(encoding="utf-8"))
        assert committed == schema.json_schema(model)

    def test_money_is_a_string_with_a_pattern_in_the_schema(self) -> None:
        exported = schema.json_schema(RatesDocument)
        usd_aud = exported["properties"]["usd_aud"]
        assert usd_aud["type"] == "string"
        assert "pattern" in usd_aud
        version = exported["properties"]["schema_version"]
        assert version["const"] == 1
        assert version["type"] == "integer"

    def test_the_export_script_writes_both(self, tmp_path: Path) -> None:
        written = schema.export(tmp_path)
        assert sorted(p.name for p in written) == [
            "spark-plans-client.v1.json",
            "spark-plans-rates.v1.json",
        ]
        for p in written:
            assert p.read_bytes().endswith(b"\n")
            assert b"\r\n" not in p.read_bytes()


class TestCheckCommand:
    def test_valid_and_invalid_files(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        good_rates = tmp_path / "rates.json"
        good_rates.write_text(json.dumps(rates_doc()), encoding="utf-8")
        good_client = tmp_path / "c01.json"
        good_client.write_text(json.dumps(client_doc()), encoding="utf-8")
        assert schema.check([good_rates, good_client]) == 0

        twice = tmp_path / "twice.json"
        twice.write_text(json.dumps(rates_doc(prices=[price(), price(input="98765")])), "utf-8")
        assert schema.check([good_rates, twice]) == 1
        out = capsys.readouterr().out
        assert "twice.json: plan document refused: schema" in out
        assert "98765" not in out
