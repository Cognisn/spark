"""``bootstrap.bedrock.managed``: the deployment's managed Bedrock connection (MP3, MP14).

The settings (managed needs a Region and the three plans settings, fail closed), the
seed on SQLite and PostgreSQL (created even after an administrator deleted it, made
to match the seed on every run, the flag cleared when the setting goes), and
Cognisn's default metering from the plan rates (once, never over the client's own).
Plan documents come from an in-memory source: Secrets Manager is never called.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from spark.bootstrap import connections as bc
from spark.bootstrap import metering as bm
from spark.bootstrap import settings as bs
from spark.connections.model import Connection, ConnectionModel, residency_record
from spark.connections.store import DatabaseConnectionStore
from spark.database import connections as repo
from spark.database import plans as plans_repo
from spark.identity import audit
from spark.plans.pricing import resolve
from spark.plans.reader import SecretValue
from spark.plans.schema import parse_client, parse_rates
from spark.plans.settings import PlanSettings, SecretArn
from tests import plans_helpers as ph
from tests.test_bootstrap_settings import _collect, _complete, _konfig, _problems

REGION = "ap-southeast-2"
AU = ("ap-southeast-2", "ap-southeast-4")
PLANS = {
    "plans__rates_secret_arn": ph.RATES_ARN,
    "plans__client_secret_arn": ph.CLIENT_ARN,
    "plans__client_id": ph.CLIENT_ID,
}
PLAN = PlanSettings(
    rates=SecretArn(ph.RATES_ARN, REGION, ph.SHARED_ACCOUNT),
    client=SecretArn(ph.CLIENT_ARN, REGION, ph.SHARED_ACCOUNT),
    client_id=ph.CLIENT_ID,
)
MODEL_C = "example.model-c-v1:0"


def _seed(**changes: Any) -> bs.BedrockSeed:
    fields: dict[str, Any] = {
        "region": REGION,
        "residency_regions": AU,
        "models": (ph.MODEL_A, ph.MODEL_B),
        "managed": True,
        "plan": PLAN,
    }
    fields.update(changes)
    return bs.BedrockSeed(**fields)


class Source:
    """The two plan documents, as Secrets Manager would answer (never called for real)."""

    def __init__(self, rates: dict[str, Any] | None = None, fail: bool = False) -> None:
        self.rates = rates if rates is not None else ph.rates_doc()
        self.fail = fail
        self.reads = 0

    def get(self, secret: SecretArn) -> SecretValue:
        from spark.plans.schema import DocumentInvalid

        self.reads += 1
        if self.fail:
            raise DocumentInvalid("secrets_manager_unavailable", "EndpointConnectionError")
        doc = self.rates if secret.arn == ph.RATES_ARN else ph.client_doc()
        return SecretValue(text=ph.text(doc), version_id="v1")


@pytest.fixture
def audited(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []

    async def emit(action: str, outcome: str = "success", **fields: Any) -> None:
        events.append({"action": action, **fields})

    monkeypatch.setattr(audit, "emit", emit)
    return events


class TestSettings:
    def test_off_by_default(self) -> None:
        seed = _collect(_konfig(**_complete(bootstrap__bedrock__region=REGION))).bedrock
        assert seed is not None and seed.managed is False and seed.plan is None

    @pytest.mark.parametrize("value", [True, "true", "TRUE", "yes", "1"])
    def test_on_with_the_plans_settings(self, value: Any) -> None:
        found = _collect(
            _konfig(
                **_complete(
                    bootstrap__bedrock__region=REGION,
                    bootstrap__bedrock__managed=value,
                    **PLANS,
                )
            )
        ).bedrock
        assert found is not None and found.managed is True
        assert found.plan == PLAN

    @pytest.mark.parametrize("value", [False, "false", "no", "0", ""])
    def test_off_values(self, value: Any) -> None:
        found = _collect(
            _konfig(
                **_complete(
                    bootstrap__bedrock__region=REGION,
                    bootstrap__bedrock__managed=value,
                    **PLANS,
                )
            )
        ).bedrock
        assert found is not None and found.managed is False

    def test_managed_without_the_plans_settings_is_refused(self) -> None:
        problems = _problems(
            _konfig(
                **_complete(bootstrap__bedrock__region=REGION, bootstrap__bedrock__managed=True)
            )
        )
        assert len(problems) == 1
        assert "bootstrap.bedrock.managed (SPARK__BOOTSTRAP__BEDROCK__MANAGED)" in problems[0]
        assert "plans.client_id" in problems[0]

    def test_managed_with_partial_plans_settings_is_refused(self) -> None:
        problems = _problems(
            _konfig(
                **_complete(
                    bootstrap__bedrock__region=REGION,
                    bootstrap__bedrock__managed=True,
                    plans__client_id=ph.CLIENT_ID,
                )
            )
        )
        assert len(problems) == 1 and "needs valid plans settings" in problems[0]
        assert ph.CLIENT_ID not in problems[0]

    def test_managed_without_a_region_is_refused(self) -> None:
        problems = _problems(_konfig(**_complete(bootstrap__bedrock__managed=True, **PLANS)))
        assert problems == [
            "bootstrap.bedrock.managed (SPARK__BOOTSTRAP__BEDROCK__MANAGED) needs "
            "bootstrap.bedrock.region (SPARK__BOOTSTRAP__BEDROCK__REGION)"
        ]

    def test_a_value_that_is_not_true_or_false_is_refused(self) -> None:
        problems = _problems(
            _konfig(
                **_complete(
                    bootstrap__bedrock__region=REGION,
                    bootstrap__bedrock__managed="maybe",
                )
            )
        )
        assert problems == [
            "bootstrap.bedrock.managed (SPARK__BOOTSTRAP__BEDROCK__MANAGED) must be true or false"
        ]


async def _stored(db: Any) -> Connection:
    found = await DatabaseConnectionStore(db).get_connection("aws-bedrock")
    assert found is not None
    return found


class TestSeed:
    async def test_created_managed(self, spark_db: Any, audited: list[dict[str, Any]]) -> None:
        result = await bc.seed_bedrock(
            spark_db, _seed(), actor="spark-bootstrap", plan_source=Source()
        )
        assert result == "created"
        stored = await _stored(spark_db)
        assert stored.managed is True
        assert stored.settings["processing"] == {
            "regions": list(AU),
            "allow_global": False,
        }
        assert audited[0]["details"]["managed"] is True

    async def test_created_again_after_an_administrator_deleted_it(
        self, spark_db: Any, audited: list[dict[str, Any]]
    ) -> None:
        unmanaged = _seed(managed=False, plan=None)
        await bc.seed_bedrock(spark_db, unmanaged, actor="spark-bootstrap")
        assert await DatabaseConnectionStore(spark_db).delete_connection("aws-bedrock")
        assert await bc.seed_bedrock(spark_db, unmanaged, actor="spark-bootstrap") == "declined"
        result = await bc.seed_bedrock(
            spark_db, _seed(), actor="spark-bootstrap", plan_source=Source()
        )
        assert result == "created"
        assert (await _stored(spark_db)).managed is True

    async def test_an_existing_connection_is_made_to_match(
        self, spark_db: Any, audited: list[dict[str, Any]]
    ) -> None:
        own = Connection(
            "aws-bedrock",
            "Our Bedrock",
            {
                "kind": "bedrock",
                "region": "us-east-1",
                "auth": {"mode": "credential_chain"},
            },
            bc.build(bs.BedrockSeed("us-east-1")).residency,
            False,
        )
        await DatabaseConnectionStore(spark_db).save_connection(own)
        result = await bc.seed_bedrock(
            spark_db, _seed(), actor="spark-bootstrap", plan_source=Source()
        )
        assert result == "managed"
        stored = await _stored(spark_db)
        assert stored.managed is True
        assert stored.settings["region"] == REGION
        assert residency_record(stored.residency)["regions"] == list(AU)
        # The client's own name and enabled state stay.
        assert (stored.name, stored.enabled) == ("Our Bedrock", False)
        event = audited[-1]
        assert event["details"]["change"] == "managed"
        assert {"region", "processing.regions", "residency", "managed"} <= set(
            event["details"]["fields"]
        )
        assert REGION not in str(event)

    async def test_a_second_run_changes_nothing(
        self, spark_db: Any, audited: list[dict[str, Any]]
    ) -> None:
        await bc.seed_bedrock(spark_db, _seed(), actor="spark-bootstrap", plan_source=Source())
        before = await _stored(spark_db)
        count = len(audited)
        result = await bc.seed_bedrock(
            spark_db, _seed(), actor="spark-bootstrap", plan_source=Source()
        )
        assert result == "exists"
        assert await _stored(spark_db) == before
        assert len(audited) == count

    async def test_the_flag_is_cleared_when_the_setting_goes(
        self, spark_db: Any, audited: list[dict[str, Any]]
    ) -> None:
        await bc.seed_bedrock(spark_db, _seed(), actor="spark-bootstrap", plan_source=Source())
        before = await _stored(spark_db)
        result = await bc.seed_bedrock(
            spark_db, _seed(managed=False, plan=None), actor="spark-bootstrap"
        )
        assert result == "unmanaged"
        after = await _stored(spark_db)
        assert after.managed is False
        assert after.settings == before.settings
        # Now an administrator may delete it.
        assert await DatabaseConnectionStore(spark_db).delete_connection("aws-bedrock")

    async def test_a_self_hosted_instance_is_unchanged(
        self, spark_db: Any, audited: list[dict[str, Any]]
    ) -> None:
        seed = _seed(managed=False, plan=None)
        assert await bc.seed_bedrock(spark_db, seed, actor="spark-bootstrap") == "created"
        stored = await _stored(spark_db)
        assert stored.managed is False
        assert await plans_repo.get_state(spark_db, bm.DONE) is None
        assert await bc.seed_bedrock(spark_db, seed, actor="spark-bootstrap") == "exists"


def _rates() -> Any:
    return resolve(parse_rates(ph.text(ph.rates_doc())), parse_client(ph.text(ph.client_doc())))


class TestDefaults:
    def test_weights_are_median_price_ratios(self) -> None:
        # MODEL_A: 12.5/2.5 = 5, 0.25/2.5 = 0.1, 3.125/2.5 = 1.25.
        # MODEL_B: 4/0.8 = 5, 0.08/0.8 = 0.1, 1/0.8 = 1.25.
        found = bm.default_metering(_rates(), [ph.MODEL_A, ph.MODEL_B], REGION)
        assert found is not None
        assert (found.input_weight, found.output_weight) == (
            Decimal(1),
            Decimal("5.00"),
        )
        assert (found.cache_read_weight, found.cache_write_weight) == (
            Decimal("0.10"),
            Decimal("1.25"),
        )

    def test_tiers_against_the_median_model(self) -> None:
        # Input prices 2.5 and 0.8; the median is 1.65. 2.5/1.65 = 1.515 (higher),
        # 0.8/1.65 = 0.485 (lower).
        found = bm.default_metering(_rates(), [ph.MODEL_A, ph.MODEL_B], REGION)
        assert found is not None
        assert found.tiers == {ph.MODEL_A: "higher", ph.MODEL_B: "lower"}
        assert found.higher_multiplier == Decimal("1.52")
        assert found.lower_multiplier == Decimal("0.48")

    def test_a_close_model_is_standard_and_empty_bands_keep_the_defaults(self) -> None:
        doc = ph.rates_doc(prices=[ph.price(), ph.price(ph.MODEL_B, input="2.6", output="13")])
        rates = resolve(parse_rates(ph.text(doc)), parse_client(ph.text(ph.client_doc())))
        found = bm.default_metering(rates, [ph.MODEL_A, ph.MODEL_B], REGION)
        assert found is not None
        assert found.tiers == {ph.MODEL_A: "standard", ph.MODEL_B: "standard"}
        assert (found.higher_multiplier, found.lower_multiplier) == (
            Decimal(2),
            Decimal("0.5"),
        )

    def test_a_cross_region_profile_is_priced_as_geographic(self) -> None:
        found = bm.default_metering(_rates(), ["au." + ph.MODEL_A], REGION)
        assert found is not None and found.output_weight == Decimal("5.00")

    def test_no_priced_model_gives_none(self) -> None:
        assert bm.default_metering(_rates(), [MODEL_C], REGION) is None
        assert bm.default_metering(_rates(), None, "eu-west-1") is None

    def test_an_uncurated_connection_gets_weights_and_no_tiers(self) -> None:
        found = bm.default_metering(_rates(), None, REGION)
        assert found is not None and found.tiers == {}


class TestApplied:
    async def test_set_once_at_bootstrap(self, spark_db: Any, audited: Any) -> None:
        source = Source()
        await bc.seed_bedrock(spark_db, _seed(), actor="spark-bootstrap", plan_source=source)
        metering = await repo.get_metering(spark_db, "aws-bedrock")
        assert metering.output_weight == 5.0 and metering.cache_read_weight == 0.1
        assert metering.higher_multiplier == 1.52 and metering.lower_multiplier == 0.48
        assert metering.base_rate_tokens == 1000
        tiers = {
            m.model_id: m.tier
            for m in await DatabaseConnectionStore(spark_db).list_models("aws-bedrock")
        }
        assert tiers == {ph.MODEL_A: "higher", ph.MODEL_B: "lower"}
        assert await plans_repo.get_state(spark_db, bm.DONE) == "applied"
        assert source.reads == 2
        # A later run does not read again or change anything.
        await bc.seed_bedrock(spark_db, _seed(), actor="spark-bootstrap", plan_source=source)
        assert source.reads == 2

    async def test_once_even_if_the_metering_row_goes(self, spark_db: Any, audited: Any) -> None:
        source = Source()
        await bc.seed_bedrock(spark_db, _seed(), actor="spark-bootstrap", plan_source=source)
        await spark_db.execute(
            "DELETE FROM connection_metering WHERE connection_id = ?", ("aws-bedrock",)
        )
        assert (
            await bm.apply_default_metering(spark_db, "aws-bedrock", _seed(), source=source)
            == "kept"
        )
        assert source.reads == 2
        assert await repo.get_metering(spark_db, "aws-bedrock") == repo.Metering("aws-bedrock")

    async def test_never_over_the_clients_own(self, spark_db: Any, audited: Any) -> None:
        await bc.seed_bedrock(spark_db, _seed(), actor="spark-bootstrap", plan_source=Source())
        await repo.save_metering(spark_db, repo.Metering("aws-bedrock", True, output_weight=3.0))
        await DatabaseConnectionStore(spark_db).save_model(
            ConnectionModel("aws-bedrock", ph.MODEL_A, True, "standard")
        )
        await plans_repo.set_state(spark_db, bm.DONE, None)
        assert (
            await bm.apply_default_metering(spark_db, "aws-bedrock", _seed(), source=Source())
            == "kept"
        )
        metering = await repo.get_metering(spark_db, "aws-bedrock")
        assert metering.output_weight == 3.0 and metering.metered is True

    async def test_a_failed_read_keeps_the_defaults_and_tries_again(
        self, spark_db: Any, audited: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        await bc.seed_bedrock(
            spark_db, _seed(), actor="spark-bootstrap", plan_source=Source(fail=True)
        )
        assert await plans_repo.get_state(spark_db, bm.DONE) is None
        assert (await repo.get_metering(spark_db, "aws-bedrock")).output_weight == 5.0
        assert "keeps the standard metering" in caplog.text
        assert (
            await bm.apply_default_metering(spark_db, "aws-bedrock", _seed(), source=Source())
            == "applied"
        )

    async def test_a_curated_model_without_a_price_is_refused_by_the_reader(
        self, spark_db: Any, audited: Any
    ) -> None:
        seed = _seed(models=(ph.MODEL_A, MODEL_C))
        assert (
            await bm.apply_default_metering(spark_db, "aws-bedrock", seed, source=Source())
            == "unavailable"
        )
