"""Server mode: the chat page's people (``participants`` in ``GET /chat/{id}/api/info``).

On PostgreSQL with warden's chain. A conversation reached through its project lists the
people who reach it so (the root cause of the "You" bug: the page knew only the owner,
so it thought the conversation unshared and called every message "You"), with names,
initials, colours and ``is_me`` for each caller. The Share dialog's ``members`` keep
listing the conversation's own members only. A stranger gets 404.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tests.test_conversation_sharing_web import (  # noqa: F401  (fixtures)
    MODEL,
    Person,
    people,
    script,
    share,
)
from tests.test_user_scoping_web import client, host, server_db  # noqa: F401

pytestmark = pytest.mark.postgres

FETCH = {"Accept": "application/json"}


def _project_conversation(people: dict[str, Person]) -> int:
    ada, cora = people["ada"], people["cora"]
    made = ada.browser.post("/projects/api", json={"name": "Plan"})
    assert made.status_code == 201, made.text
    pid = int(made.json()["project"]["id"])
    added = ada.browser.post(
        f"/projects/api/{pid}/members",
        json={"user_id": cora.warden_id, "role": "contributor", "scope": "all_conversations"},
    )
    assert added.status_code == 200, added.text
    started = ada.browser.post(
        "/conversations/api/create",
        json={"name": "In the plan", "model_id": MODEL, "project_id": pid},
    )
    assert started.status_code == 200, started.text
    return int(started.json()["id"])


def test_a_conversation_reached_through_its_project_lists_its_people(
    client: TestClient, people: dict[str, Person]
) -> None:
    ada, cora, sam = people["ada"], people["cora"], people["sam"]
    cid = _project_conversation(people)
    for who in (ada, cora):
        info = who.browser.get(f"/chat/{cid}/api/info", headers=FETCH).json()
        assert info["shared"] is True, info
        assert [
            (p["user_guid"], p["role"], p["name"], p["initials"], p["colour"], p["is_me"])
            for p in info["participants"]
        ] == [
            (ada.guid, "owner", "ada@example.com", "A", 1, who is ada),
            (cora.guid, "contributor", "cora@example.com", "C", 2, who is cora),
        ]
        # The Share dialog's members are the conversation's own
        assert [m["user_guid"] for m in info["members"]] == [ada.guid]
    assert sam.browser.get(f"/chat/{cid}/api/info", headers=FETCH).status_code == 404


def test_a_directly_shared_conversation_lists_the_same_people_as_its_members(
    client: TestClient, people: dict[str, Person]
) -> None:
    ada, cora = people["ada"], people["cora"]
    made = ada.browser.post("/conversations/api/create", json={"name": "Plain", "model_id": MODEL})
    cid = int(made.json()["id"])
    assert share(ada, cid, cora, "viewer").json()["status"] == "added"
    info = cora.browser.get(f"/chat/{cid}/api/info", headers=FETCH).json()
    keys = ("user_guid", "role", "name", "initials", "colour", "is_me")
    assert [{k: p[k] for k in keys} for p in info["participants"]] == [
        {k: m[k] for k in keys} for m in info["members"]
    ]
    assert info["shared"] is True
