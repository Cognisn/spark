"""Skill authoring on a server: every user writes to their own My Skills (SC7), one PostgreSQL.

``create_skill`` and ``update_skill`` write to the acting user's own skills in the
database, so a user, a power user and an administrator are all offered them. The real
app with warden signs in a user, a power user and an administrator (synthetic,
example.com). Each request's own permissions, as warden's chain resolves them, go to
the registry the way a chat turn hands them on, with the user's guid and the database
bridge. A skill one user writes is theirs alone until they share it: another user
cannot load or change it; shared read-only it loads but is not changed; shared as a
modifier it is changed. An administrator has no other user's skill unless shared.
Nothing is written to the instance skills folder.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from spark.database import skill_shares
from spark.identity.access import current_user_guid, tools_config_for
from spark.identity.permissions import ADMINISTRATOR, POWER_USER, USER
from spark.mode import DatabaseSettings
from spark.skills.manager import SkillsManager, set_skills_manager
from spark.tools import registry
from tests.identity_web_helpers import (
    MemorySecrets,
    another_client,
    make_user,
    server_client,
    sign_in,
    write_config,
)
from tests.test_chat_attachments_server import server_db  # noqa: F401

pytestmark = pytest.mark.postgres

ADA = "ada@example.com"
GRACE = "grace@example.com"
ROOT = "root@example.org"
AUTHORING = {"create_skill", "update_skill"}
SKILL = {
    "name": "shared-skill",
    "description": "A synthetic skill for tests.",
    "instructions": "## Steps\nDo the thing.",
}
CHANGED = {**SKILL, "instructions": "## Steps\nDo the other thing."}


@pytest.fixture
def skills_dir(tmp_path: Path) -> Iterator[Path]:
    user_dir = tmp_path / "skills"
    set_skills_manager(SkillsManager(user_dir, bundled_dir=tmp_path / "bundled"))
    yield user_dir
    set_skills_manager(None)


async def _share_by_name(ex: Any, owner: str, name: str, grantee: str, role: str) -> None:
    skill_id = await ex.fetch_value(
        "SELECT id FROM user_skills WHERE owner_guid = ? AND name = ?", (owner, name)
    )
    await skill_shares.share(ex, owner, int(skill_id), grantee, role)


@pytest.fixture
def app_client(
    tmp_path: Path,
    server_db: DatabaseSettings,  # noqa: F811
    skills_dir: Path,
) -> Iterator[TestClient]:
    with server_client(write_config(tmp_path / "config.yaml"), server_db, MemorySecrets()) as c:

        def config(request: Request) -> dict[str, Any]:
            found = tools_config_for(request, {"embedded_tools": {}})
            found["_user_guid"] = current_user_guid(request)
            found["_kg_db"] = request.app.state.sync_db
            return found

        @c.app.get("/_test/tools")  # type: ignore[attr-defined]
        def offered(request: Request) -> dict[str, Any]:
            tools = registry.get_builtin_tools(config(request))
            return {"tools": sorted(t["name"] for t in tools)}

        @c.app.post("/_test/call/{tool}")  # type: ignore[attr-defined]
        def call(request: Request, tool: str, payload: dict[str, Any]) -> dict[str, Any]:
            text, is_error = registry.execute_builtin_tool(tool, payload, config(request))
            return {"text": text, "is_error": is_error}

        @c.app.post("/_test/share")  # type: ignore[attr-defined]
        def share(request: Request, payload: dict[str, Any]) -> dict[str, Any]:
            request.app.state.sync_db.call(
                _share_by_name,
                current_user_guid(request),
                payload["name"],
                payload["grantee"],
                payload["role"],
            )
            return {"ok": True}

        yield c


def _browser(app_client: TestClient, email: str, role: str, *, first: bool = False) -> TestClient:
    make_user(app_client, email, role)
    browser = app_client if first else another_client(app_client)
    assert sign_in(browser, email).status_code == 303
    return browser


@pytest.fixture
def user(app_client: TestClient) -> TestClient:
    return _browser(app_client, ADA, USER, first=True)


@pytest.fixture
def power(app_client: TestClient, user: TestClient) -> TestClient:
    return _browser(app_client, GRACE, POWER_USER)


@pytest.fixture
def admin(app_client: TestClient, user: TestClient) -> TestClient:
    return _browser(app_client, ROOT, ADMINISTRATOR)


def _tools(browser: TestClient) -> set[str]:
    resp = browser.get("/_test/tools")
    assert resp.status_code == 200, resp.text
    return set(resp.json()["tools"])


def _call(browser: TestClient, tool: str, payload: dict[str, Any]) -> dict[str, Any]:
    resp = browser.post(f"/_test/call/{tool}", json=payload)
    assert resp.status_code == 200, resp.text
    body: dict[str, Any] = resp.json()
    return body


def _text(browser: TestClient) -> str:
    return str(_call(browser, "use_skill", {"skill_name": "shared-skill"})["text"])


def _share(owner: TestClient, role: str) -> None:
    payload = {"name": SKILL["name"], "grantee": skill_shares.EVERYONE, "role": role}
    resp = owner.post("/_test/share", json=payload)
    assert resp.status_code == 200, resp.text


def _empty(folder: Path) -> bool:
    return not folder.exists() or not list(folder.iterdir())


@pytest.mark.parametrize("who", ["user", "power", "admin"])
def test_every_role_is_offered_both_and_writes_to_their_own_skills(
    request: pytest.FixtureRequest, skills_dir: Path, who: str
) -> None:
    browser: TestClient = request.getfixturevalue(who)
    offered = _tools(browser)
    assert AUTHORING <= offered
    assert {"use_skill", "read_skill_resource"} <= offered
    body = _call(browser, "create_skill", SKILL)
    assert body["is_error"] is False, body["text"]
    assert "My Skills" in body["text"]
    assert _empty(skills_dir)
    listed = {s["name"]: s for s in browser.get("/skills/api/list").json()["skills"]}
    assert listed["shared-skill"]["section"] == "mine"
    assert "Do the thing." in _text(browser)
    updated = _call(browser, "update_skill", CHANGED)
    assert updated["is_error"] is False, updated["text"]
    assert "Do the other thing." in _text(browser)


class TestOneUsersSkill:
    def test_another_user_and_the_administrator_have_nothing_until_shared(
        self, user: TestClient, admin: TestClient
    ) -> None:
        assert _call(user, "create_skill", SKILL)["is_error"] is False
        assert _call(admin, "use_skill", {"skill_name": "shared-skill"})["is_error"] is True
        assert _call(admin, "update_skill", CHANGED)["is_error"] is True
        assert "Do the thing." in _text(user)
        # The administrator may make one of the same name: names are unique per owner.
        assert _call(admin, "create_skill", SKILL)["is_error"] is False

    def test_read_only_loads_but_does_not_change_and_a_modifier_changes(
        self, user: TestClient, power: TestClient
    ) -> None:
        assert _call(user, "create_skill", SKILL)["is_error"] is False
        _share(user, skill_shares.READER)
        assert "Do the thing." in _text(power)
        refused = _call(power, "update_skill", CHANGED)
        assert refused["is_error"] is True and "read-only" in refused["text"]
        _share(user, skill_shares.MODIFIER)
        assert _call(power, "update_skill", CHANGED)["is_error"] is False
        assert "Do the other thing." in _text(user)

    def test_the_names_are_checked(self, user: TestClient) -> None:
        assert _call(user, "create_skill", SKILL)["is_error"] is False
        again = _call(user, "create_skill", SKILL)
        assert again["is_error"] is True and "already exists" in again["text"]
        missing = _call(user, "update_skill", {**CHANGED, "name": "no-such-skill"})
        assert missing["is_error"] is True
