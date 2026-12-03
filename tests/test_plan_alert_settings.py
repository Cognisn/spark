"""The plan alert settings and the request address (MP10, MP11): their scope, defaults and
validation in the settings registry, and the audit actions."""

from __future__ import annotations

from typing import Any

import pytest

from spark.identity import audit
from spark.instance_settings import registry
from spark.instance_settings.accessor import ServerSettings
from spark.instance_settings.registry import Scope
from spark.plans import alerts
from tests.plan_alert_helpers import (
    LIN,
    MANAGED,
    MILLION,
    NOV,
    TO_ADDRESS,
    FakeDirectory,
    Recorder,
    setup,
    use,
)


@pytest.mark.parametrize(
    ("threshold", "default"), [(50, False), (75, True), (90, True), (100, True)]
)
def test_each_alert_is_a_switch_the_administrator_owns(threshold: int, default: bool) -> None:
    spec = registry.spec(f"plans.alerts.{threshold}.enabled")
    assert (spec.scope, spec.default) == (Scope.INSTANCE, default)
    assert registry.coerce(f"plans.alerts.{threshold}.enabled", True) is True
    with pytest.raises(registry.InvalidSettingError):
        registry.coerce(f"plans.alerts.{threshold}.enabled", "sometimes")


def test_the_recipients_default_to_every_administrator() -> None:
    spec = registry.spec("plans.alerts.recipients")
    assert (spec.scope, spec.default) == (Scope.INSTANCE, "all_admins")


def test_the_request_address_is_deployment_configuration_never_stored() -> None:
    spec = registry.spec("plans.requests.to_address")
    assert (spec.scope, spec.default, spec.secret) == (Scope.STARTUP, "", False)


def test_the_audit_actions_are_registered() -> None:
    for action in (
        audit.PLANS_ALERT_SENT,
        audit.PLANS_ALERT_FAILED,
        audit.PLANS_REQUEST_SENT,
        audit.PLANS_REQUEST_CANCELLED,
        audit.PLANS_REQUEST_APPLIED,
    ):
        assert action in audit.ACTIONS and action.startswith("spark.plans.")


class _Konfig:
    def get(self, key: str, default: Any = None) -> Any:
        return {"server.public_base_url": "https://spark.example.com"}.get(key, default)


class TestStoredSettingsDriveTheAlerts:
    """What the settings page writes is what ``alerts.check`` reads (SQLite and PostgreSQL)."""

    async def _source(self, db: Any) -> ServerSettings:
        source = ServerSettings(db, _Konfig())
        await source.reload()
        return source

    async def _check(self, db: Any, source: ServerSettings, mail: Recorder) -> int | None:
        return await alerts.check(
            db,
            MANAGED,
            get=lambda key: (TO_ADDRESS if key == "plans.requests.to_address" else source.get(key)),
            directory=FakeDirectory(),
            transport=mail,
            now=NOV,
        )

    async def test_a_disabled_threshold_stays_silent(self, spark_db: Any) -> None:
        await setup(spark_db)
        source = await self._source(spark_db)
        await source.set("plans.alerts.75.enabled", False, actor="g-ada")
        await source.set("plans.alerts.50.enabled", False, actor="g-ada")
        mail = Recorder()
        await use(spark_db, int(7.5 * MILLION))
        assert await self._check(spark_db, source, mail) is None
        assert mail.sent == []

    async def test_the_named_recipient_alone_gets_the_next_alert(self, spark_db: Any) -> None:
        await setup(spark_db)
        source = await self._source(spark_db)
        await source.set("plans.alerts.recipients", LIN.guid, actor="g-ada")
        mail = Recorder()
        await use(spark_db, int(7.5 * MILLION))
        assert await self._check(spark_db, source, mail) == 75
        assert mail.to() == [LIN.email]
