"""The budget a chat turn reports: the plan on the managed connection, credits elsewhere (Q140).

A turn on the deployment's managed connection reports the plan's standing (kind
``plan``, in plan currency), the same as ``GET /api/connections/{id}/plan`` and the
refusal show; a turn on any other connection reports the user's credit standing, as
before. On SQLite and PostgreSQL, over conduit's stub provider. Synthetic documents
(tests/plans_helpers.py).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from spark.connections import ConnectionRuntime
from spark.core.conversation_manager import ConversationManager
from spark.database import connections as conn_repo
from spark.database.connections import Assignment
from spark.usage import plan
from tests.credit_helpers import allow, metered, server_mode  # noqa: F401
from tests.model_helpers import stub_connection, stub_runtime
from tests.test_plan_meter import _documents, bridge  # noqa: F401

ADA = "user-ada-example"
ROLES = {"user"}


@pytest.fixture()
def runtime(bridge: Any) -> Iterator[ConnectionRuntime]:  # noqa: F811
    built = stub_runtime(
        bridge,
        connections=[stub_connection("stub"), stub_connection("lab")],
        assignments=[
            Assignment(cid, role=role)
            for cid in ("stub", "lab")
            for role in ("user", "power_user", "administrator")
        ],
    )
    try:
        yield built
    finally:
        built.close()


async def _managed(db: Any) -> None:
    """The stub connection becomes the deployment's managed one, with its plan documents."""
    await conn_repo.save_connection(
        db,
        conn_repo.ConnectionRow(
            "stub", "Bedrock", "stub", {"kind": "stub"}, {}, True, managed=True
        ),
        deployment=True,
    )
    await _documents(db)


def _turn(bridge: Any, runtime: ConnectionRuntime, model: str) -> dict[str, Any]:
    manager = ConversationManager(bridge, runtime, max_tool_iterations=5, user_guid=ADA)
    cid = manager.create_conversation("Ada's", model, ADA)
    return manager.send_message(cid, "hello", ADA, roles=ROLES)


class TestChatBudget:
    def test_a_managed_turn_reports_the_plan(
        self, bridge: Any, runtime: ConnectionRuntime, server_mode: None  # noqa: F811
    ) -> None:
        bridge.call(_managed)
        bridge.call(allow, role="user", credits=1000)
        budget = _turn(bridge, runtime, "stub/stub-echo")["budget"]
        view = bridge.call(plan.plan_view, "stub")
        assert budget["kind"] == "plan"
        for key in ("connection_id", "unit", "used", "limit", "resets_at", "period", "state"):
            assert budget[key] == view[key]
        assert (budget["connection_id"], budget["unit"], budget["limit"]) == (
            "stub",
            "AUD",
            "10",
        )

    def test_another_connection_still_reports_credits(
        self, bridge: Any, runtime: ConnectionRuntime, server_mode: None  # noqa: F811
    ) -> None:
        bridge.call(_managed)
        bridge.call(metered, "lab")
        bridge.call(allow, "lab", role="user", credits=100)
        budget = _turn(bridge, runtime, "lab/stub-echo")["budget"]
        assert "kind" not in budget
        assert (budget["unit"], budget["connection_id"], budget["limit"]) == ("credits", "lab", 100)
