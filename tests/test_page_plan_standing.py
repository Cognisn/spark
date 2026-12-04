"""The standing a page reads when it opens or its model changes (Q147), on SQLite and PostgreSQL.

``budgets.page_standing`` answers ``GET /api/usage/me`` and the debate and panel
question checks. On the deployment's managed connection it is the plan's standing (kind
``plan``, as a turn reports it after the Q140 fix) or the user's own credit standing,
whichever is worse, so a used-up plan shows its banner before anything is sent. Any
other connection answers the credit standing as before, and so does a user who may not
use the managed connection: they never see the deployment's plan. Without a connection
(the debate and panel pages) the managed plan counts when the user may use it.

Synthetic documents (tests/plans_helpers.py): the plan is 10 AUD and one call costs
4.725 AUD, so two calls are 94.5% (near the limit) and three use it up.
"""

from __future__ import annotations

from typing import Any

import pytest

from spark.usage import budgets
from spark.usage import plan as meter
from tests.credit_helpers import allow, metered, spent
from tests.test_plan_meter import (  # noqa: F401
    MANAGED,
    NOV,
    OTHER,
    _call,
    _setup,
    bridge,
    personal_mode,
    server_mode,
)

ADA = "ada"
ROLES = frozenset({"user"})


def _page(
    bridge: Any,  # noqa: F811
    connection_id: str | None = MANAGED,
    *,
    roles: frozenset[str] = ROLES,
    administrator: bool = False,
    model: str | None = None,
) -> dict[str, Any]:
    found = bridge.call(
        budgets.page_standing,
        ADA,
        roles,
        administrator=administrator,
        now=NOV,
        connection_id=connection_id,
        model=model,
    )
    return found.as_dict()  # type: ignore[no-any-return]


def _credits(bridge: Any, connection_id: str | None = MANAGED) -> dict[str, Any]:  # noqa: F811
    found = bridge.call(budgets.status_for, ADA, ROLES, now=NOV, connection_id=connection_id)
    return found.as_dict()  # type: ignore[no-any-return]


def _used(bridge: Any, calls: int) -> None:  # noqa: F811
    for _ in range(calls):
        _call(bridge, user=ADA)


@pytest.fixture()
def managed(bridge: Any, server_mode: None) -> Any:  # noqa: F811
    """A managed instance: the plan read, the managed connection assigned to Users."""
    _setup(bridge)
    bridge.call(allow, MANAGED, role="user")
    return bridge


class TestTheManagedConnection:
    def test_a_used_up_plan_is_reported(self, managed: Any) -> None:
        _used(managed, 3)
        page = _page(managed)
        view = managed.call(meter.plan_view, MANAGED, now=NOV)
        assert page["kind"] == "plan"
        assert page["state"] == "exceeded"
        for key in (
            "connection_id",
            "unit",
            "used",
            "limit",
            "resets_at",
            "period",
            "state",
        ):
            assert page[key] == view[key], key
        assert (page["connection_id"], page["unit"], page["limit"]) == (
            MANAGED,
            "AUD",
            "10",
        )

    def test_a_plan_near_its_limit_is_a_warning(self, managed: Any) -> None:
        _used(managed, 2)
        page = _page(managed)
        assert (page["kind"], page["state"], page["percent"]) == (
            "plan",
            "warning",
            94.5,
        )

    def test_a_plan_with_room_left_is_ok(self, managed: Any) -> None:
        page = _page(managed)
        assert (page["kind"], page["state"], page["used"]) == ("plan", "ok", "0")

    def test_the_model_names_the_connection(self, managed: Any) -> None:
        _used(managed, 3)
        page = _page(managed, None, model=f"{MANAGED}/example.model-a-v1:0")
        assert (page["kind"], page["state"]) == ("plan", "exceeded")

    def test_the_users_own_credits_win_when_they_are_worse(self, managed: Any) -> None:
        managed.call(metered, MANAGED)
        managed.call(allow, MANAGED, role="user", credits=100)
        managed.call(spent, ADA, 100, connection_id=MANAGED, at=NOV)
        page = _page(managed)
        assert "kind" not in page
        assert (page["unit"], page["state"], page["limit"]) == (
            "credits",
            "exceeded",
            100,
        )
        assert page == _credits(managed)

    def test_the_plan_wins_when_it_is_worse_than_the_credits(self, managed: Any) -> None:
        managed.call(metered, MANAGED)
        managed.call(allow, MANAGED, role="user", credits=10_000_000)
        _used(managed, 2)  # credits: 2,000,000 of 10,000,000 (ok); plan 94.5% (warning)
        assert _credits(managed)["state"] == "ok"
        page = _page(managed)
        assert (page["kind"], page["state"]) == ("plan", "warning")

    def test_the_plan_is_reported_when_both_are_used_up(self, managed: Any) -> None:
        managed.call(metered, MANAGED)
        managed.call(allow, MANAGED, role="user", credits=100)
        _used(managed, 3)
        assert _credits(managed)["state"] == "exceeded"
        page = _page(managed)
        assert (page["kind"], page["state"]) == ("plan", "exceeded")

    def test_the_answer_carries_no_plan_secrets_or_other_users_figures(self, managed: Any) -> None:
        _used(managed, 3)
        page = _page(managed)
        assert set(page) == {
            "kind",
            "period",
            "connection_id",
            "connection",
            "unit",
            "available",
            "used",
            "limit",
            "remaining",
            "percent",
            "state",
            "resets_at",
        }
        text = repr(page)
        for secret in ("c01", "client", "arn:", "version", "top_ups", "margin"):
            assert secret not in text, secret


class TestOtherConnectionsAndPeople:
    def test_an_unmanaged_connection_answers_the_credits_as_before(self, managed: Any) -> None:
        managed.call(metered, OTHER)
        managed.call(allow, OTHER, role="user", credits=100)
        managed.call(spent, ADA, 85, connection_id=OTHER, at=NOV)
        _used(managed, 3)
        page = _page(managed, OTHER)
        assert page == _credits(managed, OTHER)
        assert (page["unit"], page["state"]) == ("credits", "warning")

    def test_a_user_without_the_connection_is_answered_as_today(
        self,
        bridge: Any,
        server_mode: None,  # noqa: F811
    ) -> None:
        _setup(bridge)
        bridge.call(metered, MANAGED)
        bridge.call(allow, MANAGED, role="administrator")
        _used(bridge, 3)
        page = _page(bridge)
        assert "kind" not in page
        assert page == _credits(bridge)
        assert (page["state"], page["limit"]) == ("exceeded", 0)

    def test_an_administrator_reaches_an_unassigned_managed_connection(
        self,
        bridge: Any,
        server_mode: None,  # noqa: F811
    ) -> None:
        _setup(bridge)
        _used(bridge, 3)
        assert "kind" not in _page(bridge, roles=frozenset({"administrator"}))
        page = _page(bridge, roles=frozenset({"administrator"}), administrator=True)
        assert (page["kind"], page["state"]) == ("plan", "exceeded")

    def test_a_self_hosted_instance_answers_the_credits(
        self,
        bridge: Any,
        server_mode: None,  # noqa: F811
    ) -> None:
        _setup(bridge, managed=False)
        bridge.call(allow, MANAGED, role="user")
        _used(bridge, 3)
        assert _page(bridge) == _credits(bridge)

    def test_personal_mode_answers_the_credits(
        self, bridge: Any, personal_mode: None  # noqa: F811
    ) -> None:
        _setup(bridge)
        _used(bridge, 3)
        page = _page(bridge)
        assert page == _credits(bridge)
        assert page["state"] == "unlimited"


class TestWithoutAConnection:
    """The debate and panel pages ask without a connection."""

    def test_a_used_up_plan_the_user_may_use_is_reported(self, managed: Any) -> None:
        _used(managed, 3)
        page = _page(managed, None)
        assert (page["kind"], page["state"], page["connection_id"]) == (
            "plan",
            "exceeded",
            MANAGED,
        )

    def test_the_worse_of_the_plan_and_the_most_used_credits(self, managed: Any) -> None:
        managed.call(metered, OTHER)
        managed.call(allow, OTHER, role="user", credits=100)
        managed.call(spent, ADA, 100, connection_id=OTHER, at=NOV)
        page = _page(managed, None)
        assert "kind" not in page
        assert (page["connection_id"], page["state"]) == (OTHER, "exceeded")

    def test_a_plan_the_user_may_not_use_is_never_reported(
        self,
        bridge: Any,
        server_mode: None,  # noqa: F811
    ) -> None:
        _setup(bridge)
        bridge.call(allow, MANAGED, role="administrator")
        _used(bridge, 3)
        page = _page(bridge, None)
        assert "kind" not in page
        assert page == _credits(bridge, None)
