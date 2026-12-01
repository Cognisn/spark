"""Server mode: a project conversation draws on the project's other conversations, end to
end (question 106).

The real app on a PostgreSQL clone at head with warden's chain, over conduit's stub
provider, with the real embedding model; synthetic users signed in through warden. Ada
owns "Plan" with the sub-project "Detail", shared with Cora (Contributor, all
conversations), Vic (Read-only, all conversations) and Pat (Contributor, project only).

* What Ada said in her Plan conversation reaches Cora's turn in her Detail conversation,
  named by its conversation and marked as untrusted, and never Pat's turn; once Cora is
  removed from the project her next turn no longer has it.
* The Linked Conversations tab lists the included project conversations and offers
  links only outside the project.
"""

from __future__ import annotations

from typing import Any

import pytest
from conduit import ModelRequest
from conduit.providers.stub import StubTurn
from fastapi.testclient import TestClient

from tests.button_helpers import turn_context_text
from tests.test_conversation_sharing_web import FETCH, Person, Script, install_runtime
from tests.test_projects_web import (  # noqa: F401
    add_member,
    mail,
    people,
    plan,
    started,
    storage,
)
from tests.test_user_scoping_web import client, host, server_db  # noqa: F401

pytestmark = pytest.mark.postgres

SAID = "The tide tables for the survey say high water is at noon on Tuesday."


class Recording(Script):
    """The stub's answers, recording each request's system prompt and turn context."""

    def __init__(self) -> None:
        super().__init__()
        self.systems: list[str] = []
        self.contexts: list[str] = []

    def __call__(self, request: ModelRequest, index: int) -> StubTurn:
        self.systems.append(str(request.system or ""))
        self.contexts.append(turn_context_text(request))
        return super().__call__(request, index)


@pytest.fixture
def script(client: TestClient) -> Recording:
    held = Recording()
    install_runtime(client.app, held, ("user", "power_user", "auditor", "administrator"))
    return held


def with_retrieval(who: Person, pid: int, name: str) -> int:
    cid = started(who, pid, name)
    saved = who.browser.post(f"/chat/{cid}/api/settings", json={"rag_enabled": True})
    assert saved.status_code == 200, saved.text
    return cid


def send(who: Person, cid: int, text: str) -> None:
    sent = who.browser.post(f"/chat/{cid}/api/send", json={"message": text})
    assert sent.status_code == 200, sent.text


def heard(script: Recording) -> str:
    """The retrieved context of the latest call: its turn context."""
    assert script.contexts
    return script.contexts[-1]


def test_a_sibling_passage_reaches_only_those_who_may_read_it(
    people: dict[str, Person], plan: dict[str, int], script: Recording
) -> None:
    adas = with_retrieval(people["ada"], plan["plan"], "Tide planning")
    send(people["ada"], adas, SAID)

    coras = with_retrieval(people["cora"], plan["detail"], "Cora's survey")
    send(people["cora"], coras, SAID)
    system = heard(script)
    assert 'from the project conversation "Tide planning"' in system
    assert "high water is at noon" in system
    assert system.index("<untrusted-content") < system.index("high water is at noon on Tuesday")
    assert "high water is at noon" not in script.systems[-1]

    # Pat (project only) reads none of the others' conversations.
    pats = with_retrieval(people["pat"], plan["plan"], "Pat's notes")
    send(people["pat"], pats, SAID)
    assert "Tide planning" not in heard(script)
    assert "from the project conversation" not in heard(script)

    # Removed from the project, Cora keeps her conversation but not the project's.
    removed = people["ada"].browser.delete(
        f"/projects/api/{plan['plan']}/members/{people['cora'].guid}"
    )
    assert removed.status_code == 200, removed.text
    send(people["cora"], coras, SAID)
    assert "Tide planning" not in heard(script)


def test_the_links_tab_lists_the_project_and_links_outside_it(
    people: dict[str, Person], plan: dict[str, int], script: Recording
) -> None:
    ada = people["ada"]
    adas = started(ada, plan["plan"], "Ada's plan")
    coras = started(people["cora"], plan["detail"], "Cora's detail")
    loose = ada.browser.post(
        "/conversations/api/create", json={"name": "Ada loose", "model_id": "stub/model-a"}
    )
    assert loose.status_code == 200, loose.text
    loose_id = int(loose.json()["id"])

    tab = ada.browser.get(f"/chat/{adas}/api/links", headers=FETCH)
    assert tab.status_code == 200, tab.text
    body: dict[str, Any] = tab.json()
    assert body["project"] == [{"id": coras, "name": "Cora's detail"}]
    offered = {int(c["id"]) for c in body["available"]}
    assert loose_id in offered and coras not in offered

    # Outside the project, the tab offers the project's conversations and includes none.
    tab = ada.browser.get(f"/chat/{loose_id}/api/links", headers=FETCH)
    assert tab.json()["project"] == []
    assert adas in {int(c["id"]) for c in tab.json()["available"]}

    # Pat sees only his own: nothing included in his conversation.
    pats = started(people["pat"], plan["plan"], "Pat's")
    tab = people["pat"].browser.get(f"/chat/{pats}/api/links", headers=FETCH)
    assert tab.status_code == 200 and tab.json()["project"] == []
