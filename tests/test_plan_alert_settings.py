"""The plan alert settings and the request address (MP10, MP11): their scope, defaults and
validation in the settings registry, and the audit actions."""

from __future__ import annotations

import pytest

from spark.identity import audit
from spark.instance_settings import registry
from spark.instance_settings.registry import Scope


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
