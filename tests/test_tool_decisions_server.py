"""Server mode: stored tool decisions in the tools panel (PostgreSQL, warden).

Ada owns a conversation shared with Cora (contributor) and Vic (viewer); Sam is a
stranger. Ada lists and clears her own stored decisions; Cora and Vic may not manage
the conversation (403) and Sam may not see it (404), so none of them lists or clears
Ada's decisions, and clearing never touches another member's own decision.
"""

from __future__ import annotations

from typing import Any

import pytest

from spark.database import tool_permissions
from tests.test_conversation_sharing_web import (  # noqa: F401 - fixtures used by name
    Person,
    people,
    script,
    shared,
)
from tests.test_user_scoping_web import client, host, server_db  # noqa: F401

pytestmark = pytest.mark.postgres


def _db(person_: Person) -> Any:
    return person_.browser.app.state.sync_db  # type: ignore[attr-defined]


def _state(person_: Person, cid: int, tool: str) -> str | None:
    return _db(person_).call(tool_permissions.check_tool_permission, person_.guid, cid, tool)


def _deny(person_: Person, cid: int, tool: str) -> None:
    _db(person_).call(tool_permissions.set_tool_permission, cid, tool, "denied", person_.guid)


def test_the_owner_lists_and_clears_their_own(
    people: dict[str, Person], shared: int  # noqa: F811
) -> None:
    ada, cora = people["ada"], people["cora"]
    _deny(ada, shared, "create_diagram")
    _deny(cora, shared, "create_diagram")
    url = f"/chat/{shared}/api/tools/decisions"
    got = ada.browser.get(url)
    assert got.status_code == 200
    assert got.json()["conversation"] == [{"tool_name": "create_diagram", "state": "denied"}]
    cleared = ada.browser.post(f"{url}/clear", json={"tool_name": "create_diagram"})
    assert cleared.status_code == 200
    assert _state(ada, shared, "create_diagram") is None
    assert _state(cora, shared, "create_diagram") == "denied"


@pytest.mark.parametrize(("who", "status"), [("cora", 403), ("vic", 403), ("sam", 404)])
def test_nobody_else_lists_or_clears_the_owners(
    people: dict[str, Person], shared: int, who: str, status: int  # noqa: F811
) -> None:
    ada = people["ada"]
    _deny(ada, shared, "create_diagram")
    url = f"/chat/{shared}/api/tools/decisions"
    other = people[who].browser
    assert other.get(url).status_code == status
    assert other.post(f"{url}/clear", json={"tool_name": "create_diagram"}).status_code == status
    assert _state(ada, shared, "create_diagram") == "denied"
