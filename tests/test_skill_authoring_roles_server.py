"""Skill authoring is for administrators on a server: three signed-in users, one PostgreSQL.

Skills live in one folder every user shares, so the model's ``create_skill`` and
``update_skill`` are offered to, and run for, the administrator only. The real app with
warden signs in a user, a power user and an administrator (synthetic, example.com). Each
request's own permissions, as warden's chain resolves them, go to the registry the way a
chat turn hands them on. A user is neither offered the tools nor able to run them by
name (nothing is written to the skills folder), and still loads a skill with
``use_skill``.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from spark.identity.access import tools_config_for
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


@pytest.fixture
def skills_dir(tmp_path: Path) -> Iterator[Path]:
    user_dir = tmp_path / "skills"
    set_skills_manager(SkillsManager(user_dir, bundled_dir=tmp_path / "bundled"))
    yield user_dir
    set_skills_manager(None)


@pytest.fixture
def app_client(
    tmp_path: Path,
    server_db: DatabaseSettings,  # noqa: F811
    skills_dir: Path,
) -> Iterator[TestClient]:
    with server_client(write_config(tmp_path / "config.yaml"), server_db, MemorySecrets()) as c:

        @c.app.get("/_test/tools")  # type: ignore[attr-defined]
        def offered(request: Request) -> dict[str, Any]:
            config = tools_config_for(request, {"embedded_tools": {}})
            return {"tools": sorted(t["name"] for t in registry.get_builtin_tools(config))}

        @c.app.post("/_test/call/{tool}")  # type: ignore[attr-defined]
        def call(request: Request, tool: str, payload: dict[str, Any]) -> dict[str, Any]:
            config = tools_config_for(request, {"embedded_tools": {}})
            text, is_error = registry.execute_builtin_tool(tool, payload, config)
            return {"text": text, "is_error": is_error}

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


def _empty(folder: Path) -> bool:
    return not folder.exists() or not list(folder.iterdir())


class TestUser:
    def test_is_not_offered_the_authoring_tools(self, user: TestClient) -> None:
        offered = _tools(user)
        assert not AUTHORING & offered
        assert {"use_skill", "read_skill_resource"} <= offered

    @pytest.mark.parametrize("tool", sorted(AUTHORING))
    def test_direct_call_is_refused(self, user: TestClient, skills_dir: Path, tool: str) -> None:
        body = _call(user, tool, SKILL)
        assert body["is_error"] is True
        assert "your role does not allow skill authoring tools" in body["text"]
        assert _empty(skills_dir)


class TestPowerUser:
    def test_is_not_offered_the_authoring_tools(self, power: TestClient) -> None:
        offered = _tools(power)
        assert not AUTHORING & offered
        assert "use_skill" in offered

    @pytest.mark.parametrize("tool", sorted(AUTHORING))
    def test_direct_call_is_refused(self, power: TestClient, skills_dir: Path, tool: str) -> None:
        body = _call(power, tool, SKILL)
        assert body["is_error"] is True
        assert _empty(skills_dir)


class TestAdministrator:
    def test_is_offered_both_and_creates_a_skill(self, admin: TestClient, skills_dir: Path) -> None:
        assert AUTHORING <= _tools(admin)
        body = _call(admin, "create_skill", SKILL)
        assert body["is_error"] is False, body["text"]
        assert (skills_dir / "shared-skill" / "SKILL.md").is_file()


class TestLoadingStaysOpen:
    def test_user_loads_a_skill_the_administrator_made(
        self, user: TestClient, admin: TestClient
    ) -> None:
        assert _call(admin, "create_skill", SKILL)["is_error"] is False
        body = _call(user, "use_skill", {"skill_name": "shared-skill"})
        assert body["is_error"] is False, body["text"]
        assert "Do the thing." in body["text"]
