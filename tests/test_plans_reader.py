"""Reading the plan documents through Secrets Manager (botocore Stubber; never real AWS)."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import boto3
import pytest
from botocore.exceptions import EndpointConnectionError
from botocore.stub import Stubber

from spark.database import plans as repo
from spark.identity import audit
from spark.plans import reader as reader_module
from spark.plans.reader import AwsSecrets, PlanReader
from spark.plans.settings import PlanSettings, PlansNotConfigured, parse_arn
from tests.plans_helpers import (
    CLIENT_ARN,
    CLIENT_ID,
    MODEL_B,
    RATES_ARN,
    REGION,
    client_doc,
    price,
    rates_doc,
)

NOW = datetime(2026, 3, 10, 2, 0, tzinfo=UTC)
VERSION = "EXAMPLE1-90ab-cdef-fedc-ba987EXAMPLE"
# A value no fixture document uses, so a leak into a log or audit event is visible.
MARKER_PRICE = "7.654321"


def settings(rates_arn: str = RATES_ARN, client_arn: str = CLIENT_ARN) -> PlanSettings:
    plan = PlanSettings.from_settings(
        {
            "plans.rates_secret_arn": rates_arn,
            "plans.client_secret_arn": client_arn,
            "plans.client_id": CLIENT_ID,
        }
    )
    assert plan is not None
    return plan


class Clients:
    """One stubbed Secrets Manager client per Region, as AwsSecrets asks for them."""

    def __init__(self) -> None:
        self.stubbers: dict[str, Stubber] = {}
        self.regions: list[str] = []
        self.clients: dict[str, Any] = {}

    def __call__(self, region: str) -> Any:
        self.regions.append(region)
        if region in self.clients:  # one client per Region, across readers
            return self.clients[region]
        client = boto3.client(
            "secretsmanager",
            region_name=region,
            aws_access_key_id="AKIDEXAMPLE",
            aws_secret_access_key="example-dev-only",
        )
        stubber = Stubber(client)
        self.stubbers[region] = stubber
        for queued in self._queued.pop(region, []):
            queued(stubber)
        stubber.activate()
        self.clients[region] = client
        return client

    _queued: dict[str, list[Any]]

    def queue(self, region: str, add: Any) -> None:
        if region in self.stubbers:
            add(self.stubbers[region])
        else:
            self._queued.setdefault(region, []).append(add)


@pytest.fixture
def clients() -> Iterator[Clients]:
    made = Clients()
    made._queued = {}
    yield made
    for stubber in made.stubbers.values():
        stubber.assert_no_pending_responses()


def answer(clients: Clients, arn: str, document: dict[str, Any] | str) -> None:
    text = document if isinstance(document, str) else json.dumps(document)
    region = parse_arn(arn).region
    clients.queue(
        region,
        lambda stubber: stubber.add_response(
            "get_secret_value",
            {
                "ARN": arn,
                "Name": arn.split(":secret:")[1],
                "VersionId": VERSION,
                "SecretString": text,
                "VersionStages": ["AWSCURRENT"],
            },
            {"SecretId": arn},
        ),
    )


def refuse(clients: Clients, arn: str, code: str) -> None:
    clients.queue(
        parse_arn(arn).region,
        lambda stubber: stubber.add_client_error(
            "get_secret_value",
            service_error_code=code,
            service_message="refused",
            http_status_code=400,
            expected_params={"SecretId": arn},
        ),
    )


@pytest.fixture
def audited(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []

    async def emit(action: str, outcome: str = "success", **fields: Any) -> int:
        events.append({"action": action, "outcome": outcome, **fields})
        return len(events)

    monkeypatch.setattr(audit, "emit", emit)
    return events


def make_reader(clients: Clients, plan: PlanSettings | None = None, **kwargs: Any) -> PlanReader:
    return PlanReader(
        plan or settings(),
        source=AwsSecrets(client_for=clients),
        clock=lambda: NOW,
        **kwargs,
    )


async def seed(db: Any, clients: Clients) -> None:
    """A first good read, so a last good copy exists."""
    answer(clients, RATES_ARN, rates_doc())
    answer(clients, CLIENT_ARN, client_doc())
    outcome = await make_reader(clients).refresh(db)
    assert outcome.ok


async def stored_versions(db: Any) -> tuple[str, str]:
    rates = await repo.get_document(db, "rates", "current")
    client = await repo.get_document(db, "client", "current")
    assert rates is not None and client is not None
    return json.loads(rates.document)["usd_aud"], json.loads(client.document)["plan"]["amount"]


class TestSettings:
    def test_unset_means_no_plan(self) -> None:
        assert PlanSettings.from_settings({}) is None
        assert PlanSettings.from_settings(None) is None

    def test_partly_set_is_refused_naming_the_missing_key(self) -> None:
        with pytest.raises(PlansNotConfigured) as info:
            PlanSettings.from_settings({"plans.rates_secret_arn": RATES_ARN})
        assert "plans.client_secret_arn" in str(info.value)
        assert "plans.client_id" in str(info.value)

    @pytest.mark.parametrize(
        "arn",
        [
            "example/plans/rates",  # a name: another account's secret needs a full ARN
            "arn:aws:s3:::example-bucket",
            "arn:aws:secretsmanager:ap-southeast-2:1111:secret:x",
            "arn:aws:secretsmanager:Sydney:111122223333:secret:x",
        ],
    )
    def test_a_secret_is_a_full_arn(self, arn: str) -> None:
        with pytest.raises(PlansNotConfigured) as info:
            settings(rates_arn=arn)
        assert "plans.rates_secret_arn" in str(info.value)
        assert arn not in str(info.value)

    def test_the_region_and_account_come_from_the_arn(self) -> None:
        plan = settings(client_arn=CLIENT_ARN.replace("ap-southeast-2", "ap-southeast-4"))
        assert plan.rates.region == "ap-southeast-2"
        assert plan.rates.account == "111122223333"
        assert plan.client.region == "ap-southeast-4"

    def test_the_client_id_is_checked(self) -> None:
        with pytest.raises(PlansNotConfigured):
            PlanSettings.from_settings(
                {
                    "plans.rates_secret_arn": RATES_ARN,
                    "plans.client_secret_arn": CLIENT_ARN,
                    "plans.client_id": "no spaces",
                }
            )


class TestReading:
    async def test_a_cross_account_read_by_full_arn_in_the_arns_region(
        self, spark_db: Any, clients: Clients, audited: list[dict[str, Any]]
    ) -> None:
        client_arn = CLIENT_ARN.replace("ap-southeast-2", "ap-southeast-4")
        answer(clients, RATES_ARN, rates_doc())
        answer(clients, client_arn, client_doc())
        outcome = await make_reader(clients, settings(client_arn=client_arn)).refresh(spark_db)
        assert outcome.ok
        assert sorted(clients.regions) == ["ap-southeast-2", "ap-southeast-4"]
        stored = await repo.get_document(spark_db, "rates", "current")
        assert stored is not None
        assert stored.version_id == VERSION
        assert stored.effective_from == "2026-01-01"
        assert len(stored.sha256) == 64
        client = await repo.get_document(spark_db, "client", "current")
        assert client is not None and client.client_id == CLIENT_ID
        assert await repo.get_state(spark_db, reader_module.LAST_SUCCESS) is not None
        assert audited == []

    async def test_a_document_effective_later_is_held_pending(
        self, spark_db: Any, clients: Clients, audited: list[dict[str, Any]]
    ) -> None:
        await seed(spark_db, clients)
        answer(clients, RATES_ARN, rates_doc(effective_from="2026-04-01", usd_aud="1.6"))
        answer(clients, CLIENT_ARN, client_doc())
        assert (await make_reader(clients).refresh(spark_db)).ok
        current = await repo.get_document(spark_db, "rates", "current")
        pending = await repo.get_document(spark_db, "rates", "pending")
        assert current is not None and json.loads(current.document)["usd_aud"] == "1.5"
        assert pending is not None and pending.effective_from == "2026-04-01"

    async def test_a_pending_copy_is_promoted_on_its_date(
        self, spark_db: Any, clients: Clients
    ) -> None:
        await repo.put_document(
            spark_db,
            "rates",
            "pending",
            client_id="",
            document=json.dumps(rates_doc(effective_from="2026-03-10", usd_aud="1.6")),
            version_id="p",
            sha256="x",
            effective_from="2026-03-10",
            read_at="t",
        )
        answer(clients, RATES_ARN, rates_doc(effective_from="2026-05-01", usd_aud="1.7"))
        answer(clients, CLIENT_ARN, client_doc())
        assert (await make_reader(clients).refresh(spark_db)).ok
        current = await repo.get_document(spark_db, "rates", "current")
        pending = await repo.get_document(spark_db, "rates", "pending")
        assert current is not None and current.version_id == "p"
        assert pending is not None and pending.effective_from == "2026-05-01"


class TestFailuresKeepTheLastGoodCopy:
    async def check_kept(
        self,
        db: Any,
        audited: list[dict[str, Any]],
        caplog: pytest.LogCaptureFixture,
        outcome: Any,
        kind: str,
        reason: str,
    ) -> None:
        assert not outcome.ok
        assert (outcome.kind, outcome.reason) == (kind, reason)
        assert await stored_versions(db) == ("1.5", "500")
        assert len(audited) == 1
        event = audited[0]
        assert event["action"] == audit.PLANS_READ_FAILED
        assert event["outcome"] == "failure"
        assert event["resource_id"] == kind
        assert event["details"]["reason"] == reason
        assert MARKER_PRICE not in json.dumps(audited)
        assert MARKER_PRICE not in caplog.text
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1 and reason in warnings[0].getMessage()

    async def test_secrets_manager_refusing(
        self,
        spark_db: Any,
        clients: Clients,
        audited: list[dict[str, Any]],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        await seed(spark_db, clients)
        refuse(clients, RATES_ARN, "AccessDeniedException")
        with caplog.at_level(logging.DEBUG, logger="spark.plans"):
            outcome = await make_reader(clients).refresh(spark_db)
        await self.check_kept(
            spark_db, audited, caplog, outcome, "rates", "secrets_manager_refused"
        )
        assert audited[0]["details"]["fields"] == "AccessDeniedException"

    async def test_secrets_manager_unreachable(
        self,
        spark_db: Any,
        clients: Clients,
        audited: list[dict[str, Any]],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        await seed(spark_db, clients)

        class Down:
            def get_secret_value(self, **_: Any) -> Any:
                raise EndpointConnectionError(endpoint_url="https://secretsmanager.example.com")

        reader = PlanReader(
            settings(),
            source=AwsSecrets(client_for=lambda _: Down()),
            clock=lambda: NOW,
        )
        with caplog.at_level(logging.DEBUG, logger="spark.plans"):
            outcome = await reader.refresh(spark_db)
        await self.check_kept(
            spark_db, audited, caplog, outcome, "rates", "secrets_manager_unavailable"
        )

    async def test_a_malformed_document(
        self,
        spark_db: Any,
        clients: Clients,
        audited: list[dict[str, Any]],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        await seed(spark_db, clients)
        answer(clients, RATES_ARN, rates_doc())
        answer(clients, CLIENT_ARN, '{"plan": ' + MARKER_PRICE)
        with caplog.at_level(logging.DEBUG, logger="spark.plans"):
            outcome = await make_reader(clients).refresh(spark_db)
        await self.check_kept(spark_db, audited, caplog, outcome, "client", "malformed")

    async def test_a_schema_refusal_names_fields_never_values(
        self,
        spark_db: Any,
        clients: Clients,
        audited: list[dict[str, Any]],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        await seed(spark_db, clients)
        answer(clients, RATES_ARN, rates_doc(margin=float(MARKER_PRICE)))
        answer(clients, CLIENT_ARN, client_doc())
        with caplog.at_level(logging.DEBUG, logger="spark.plans"):
            outcome = await make_reader(clients).refresh(spark_db)
        await self.check_kept(spark_db, audited, caplog, outcome, "rates", "schema")
        assert audited[0]["details"]["fields"] == "margin"

    async def test_a_document_missing_a_price(
        self,
        spark_db: Any,
        clients: Clients,
        audited: list[dict[str, Any]],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        await seed(spark_db, clients)
        answer(clients, RATES_ARN, rates_doc(usd_aud="1.6"))
        answer(clients, CLIENT_ARN, client_doc())

        async def enabled() -> list[tuple[str, str]]:
            return [("global." + MODEL_B, REGION)]

        with caplog.at_level(logging.DEBUG, logger="spark.plans"):
            outcome = await make_reader(clients, enabled_models=enabled).refresh(spark_db)
        await self.check_kept(spark_db, audited, caplog, outcome, "rates", "price_missing")

    async def test_a_value_far_outside_the_last_good_copy(
        self,
        spark_db: Any,
        clients: Clients,
        audited: list[dict[str, Any]],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        await seed(spark_db, clients)
        answer(clients, RATES_ARN, rates_doc(prices=[price(input=MARKER_PRICE)]))
        answer(clients, CLIENT_ARN, client_doc())
        with caplog.at_level(logging.DEBUG, logger="spark.plans"):
            outcome = await make_reader(clients).refresh(spark_db)
        await self.check_kept(spark_db, audited, caplog, outcome, "rates", "change_too_large")
        assert audited[0]["details"]["fields"] == "prices.input"

    async def test_a_client_override_far_outside(
        self,
        spark_db: Any,
        clients: Clients,
        audited: list[dict[str, Any]],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        answer(clients, RATES_ARN, rates_doc())
        answer(clients, CLIENT_ARN, client_doc(overrides={"margin": "0.1"}))
        assert (await make_reader(clients).refresh(spark_db)).ok
        answer(clients, RATES_ARN, rates_doc())
        answer(clients, CLIENT_ARN, client_doc(overrides={"margin": "0.9"}))
        with caplog.at_level(logging.DEBUG, logger="spark.plans"):
            outcome = await make_reader(clients).refresh(spark_db)
        assert (outcome.kind, outcome.reason) == ("client", "change_too_large")

    async def test_another_clients_document_is_refused(
        self, spark_db: Any, clients: Clients, audited: list[dict[str, Any]]
    ) -> None:
        await seed(spark_db, clients)
        answer(clients, RATES_ARN, rates_doc())
        answer(clients, CLIENT_ARN, client_doc(client_id="c02"))
        outcome = await make_reader(clients).refresh(spark_db)
        assert (outcome.kind, outcome.reason) == ("client", "client_mismatch")
        assert await stored_versions(spark_db) == ("1.5", "500")

    async def test_all_or_nothing_a_good_rates_document_waits_for_a_good_client_one(
        self, spark_db: Any, clients: Clients, audited: list[dict[str, Any]]
    ) -> None:
        await seed(spark_db, clients)
        answer(clients, RATES_ARN, rates_doc(usd_aud="1.6"))
        answer(clients, CLIENT_ARN, "{}")
        assert not (await make_reader(clients).refresh(spark_db)).ok
        assert await stored_versions(spark_db) == ("1.5", "500")

    async def test_with_no_last_good_copy_nothing_is_stored(
        self, spark_db: Any, clients: Clients, audited: list[dict[str, Any]]
    ) -> None:
        refuse(clients, RATES_ARN, "ResourceNotFoundException")
        assert not (await make_reader(clients).refresh(spark_db)).ok
        assert await repo.get_document(spark_db, "rates", "current") is None
        assert await repo.get_document(spark_db, "client", "current") is None


class TestReportedOnce:
    async def test_the_same_failure_is_audited_once_until_a_read_succeeds(
        self,
        spark_db: Any,
        clients: Clients,
        audited: list[dict[str, Any]],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        await seed(spark_db, clients)
        reader = make_reader(clients)
        with caplog.at_level(logging.DEBUG, logger="spark.plans"):
            for _ in range(3):
                refuse(clients, RATES_ARN, "AccessDeniedException")
                await reader.refresh(spark_db)
        assert len(audited) == 1
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1

        refuse(clients, RATES_ARN, "DecryptionFailure")
        await reader.refresh(spark_db)
        assert len(audited) == 2  # a different failure is reported

        answer(clients, RATES_ARN, rates_doc())
        answer(clients, CLIENT_ARN, client_doc())
        assert (await reader.refresh(spark_db)).ok
        assert await repo.get_state(spark_db, reader_module.LAST_FAILURE) is None
        refuse(clients, RATES_ARN, "DecryptionFailure")
        await reader.refresh(spark_db)
        assert len(audited) == 3  # reported again after a success


class TestRegistry:
    def test_the_plan_settings_are_start_up_configuration(self) -> None:
        from spark.instance_settings import registry
        from spark.instance_settings.registry import Scope
        from spark.plans import settings as plan_settings

        for key in plan_settings.KEYS:
            spec = registry.spec(key)
            assert spec.scope is Scope.STARTUP, key
            assert not spec.secret, key
            assert spec.default == ""
            assert key not in registry.offered_keys(Scope.INSTANCE)
