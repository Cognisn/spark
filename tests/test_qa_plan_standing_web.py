"""A debate or panel question in QA reads the page's standing, the plan included (Q147).

The question check asks ``budgets.page_standing`` for the judge's or moderator's model,
so a used-up managed plan refuses the question with 429 and the plan's standing (kind
``plan``), unstored, as a used-up allowance already did. Personal mode has no plan, so
the standing is a stand-in here; the standing itself is tested on SQLite and PostgreSQL
in ``test_page_plan_standing.py`` and ``test_usage_plan_web_server.py``.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from spark.database import debates
from spark.usage import budgets
from spark.usage.plan import PlanStanding
from tests.test_debate_endpoints import DEBATE_PAYLOAD
from tests.test_panel_endpoints import PANEL_PAYLOAD
from tests.test_usage_stream_web import LOCAL, _call, client  # noqa: F401

USED_UP = PlanStanding(
    "bedrock-example",
    "Example Bedrock",
    "2026-12",
    currency="AUD",
    amount=Decimal(10),
    total=Decimal(10),
    used=Decimal("10.5"),
)


def _used_up_plan(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    asked: list[dict[str, Any]] = []

    async def standing(db: Any, user: str, roles: Any, **kwargs: Any) -> PlanStanding:
        asked.append({"user": user, **kwargs})
        return USED_UP

    monkeypatch.setattr(budgets, "page_standing", standing)
    return asked


@pytest.mark.parametrize(
    ("payload", "path"),
    [(DEBATE_PAYLOAD, "/debate/api/prompt"), (PANEL_PAYLOAD, "/panel/api/prompt")],
    ids=["debate", "panel"],
)
def test_a_used_up_plan_refuses_the_question_unstored(
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    payload: dict[str, Any],
    path: str,
) -> None:
    cid = client.post("/conversations/api/create", json=payload).json()["id"]
    _call(client, debates.update_debate_state, LOCAL, cid, "qa")
    asked = _used_up_plan(monkeypatch)
    before = _call(client, debates.get_turns, LOCAL, cid)
    resp = client.post(path, json={"conversation_id": cid, "message": "Why?"})
    assert resp.status_code == 429
    body = resp.json()
    assert body["error"] == USED_UP.refusal_message()
    assert (body["budget"]["kind"], body["budget"]["state"]) == ("plan", "exceeded")
    assert _call(client, debates.get_turns, LOCAL, cid) == before
    assert [(a["user"], a["model"]) for a in asked] == [(LOCAL, "stub-model")]
