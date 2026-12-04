"""Skill sharing through the real app on a server (SC6 to SC9), one PostgreSQL.

Synthetic users (example.com) sign in through warden: Ada owns a skill, Rita and Max
are given it, Sam is a stranger and Root is the administrator. Every route answers
404 for another user's skill that is not shared with the caller, each role has exactly
its rights, the owner alone shares, changes, removes, transfers and deletes (each
audited), the page lists three sections, and the instance folder of earlier releases
moves to the earliest active administrator on the first request. Each refusal here was
mutation-checked.
"""

from __future__ import annotations

import io
import uuid
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from warden.audit import AuditQuery, list_events
from warden.audit.store import AuditRow

from spark.identity import audit as spark_audit
from spark.identity.db import warden_database
from spark.identity.permissions import ADMINISTRATOR, AUDITOR, USER
from spark.mode import DatabaseSettings, Dialect
from spark.skills.manager import SkillsManager
from tests.identity_web_helpers import (
    another_client,
    make_user,
    server_client,
    sign_in,
    write_config,
)
from tests.test_skills_manager import make_skill

pytestmark = pytest.mark.postgres

FETCH = {"Accept": "application/json"}
SKILL = "ada-notes"


def _zip(name: str, extra: dict[str, bytes] | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            f"{name}/SKILL.md",
            f"---\nname: {name}\ndescription: A synthetic skill.\n---\n\nDo the thing.\n",
        )
        for path, data in (extra or {}).items():
            zf.writestr(f"{name}/{path}", data)
    return buf.getvalue()


@pytest.fixture
def server_db(pg_server: str, _pg_template: str) -> Iterator[DatabaseSettings]:
    base, _, _ = pg_server.rpartition("/")
    name = f"t_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(pg_server, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}" TEMPLATE "{_pg_template}"')
    try:
        yield DatabaseSettings(Dialect.POSTGRESQL, url=f"{base}/{name}")
    finally:
        with psycopg.connect(pg_server, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture
def manager(tmp_path: Path) -> SkillsManager:
    make_skill(tmp_path / "bundled", "built-in-charts", description="Draw charts.")
    return SkillsManager(tmp_path / "skills", bundled_dir=tmp_path / "bundled")


@pytest.fixture
def client(
    tmp_path: Path, server_db: DatabaseSettings, manager: SkillsManager
) -> Iterator[TestClient]:
    with server_client(write_config(tmp_path / "config.yaml"), server_db) as test_client:
        test_client.app.state.skills_manager = manager  # type: ignore[attr-defined]
        yield test_client


class Person:
    def __init__(self, client: TestClient, email: str, *roles: str) -> None:
        self.warden_id = str(make_user(client, email, *roles))
        self.browser = another_client(client)
        assert sign_in(self.browser, email).status_code == 303
        self.guid = str(self.browser.get("/auth/session", headers=FETCH).json()["user_guid"])
        self.email = email

    def skills(self) -> dict[str, dict[str, Any]]:
        resp = self.browser.get("/skills/api/list")
        assert resp.status_code == 200, resp.text
        return {f"{s['section']}:{s['name']}": s for s in resp.json()["skills"]}


@pytest.fixture
def people(client: TestClient) -> dict[str, Person]:
    found = {
        "root": Person(client, "root@example.org", ADMINISTRATOR),
        "ada": Person(client, "ada@example.com", USER),
        "rita": Person(client, "rita@example.com", USER),
        "max": Person(client, "max@example.com", USER),
        "sam": Person(client, "sam@example.com", USER),
    }
    return found


@pytest.fixture
def skill_id(people: dict[str, Person]) -> int:
    ada = people["ada"].browser
    resp = ada.post(
        "/skills/api/import",
        files={"file": ("s.zip", _zip(SKILL, {"notes.md": b"Notes."}), "application/zip")},
    )
    assert resp.status_code == 200, resp.text
    found = people["ada"].skills()[f"mine:{SKILL}"]
    return int(found["id"])


def _share(person: Person, skill_id: int, **payload: Any) -> Any:
    return person.browser.post("/skills/api/share", json={"id": skill_id, **payload})


def _rows(client: TestClient, action: str) -> list[AuditRow]:
    app: Any = client.app

    async def read() -> list[AuditRow]:
        current = spark_audit.current()
        if current is not None:
            await current.drain()
        page = await list_events(warden_database(app.state.database), AuditQuery(actions=(action,)))
        return page.rows

    rows: list[AuditRow] = client.portal.call(read)  # type: ignore[attr-defined]
    return rows


def _routes(browser: TestClient, skill_id: int) -> dict[str, int]:
    """Every skill route, called on ``skill_id``: the status each answers."""
    resource = {"id": str(skill_id), "path": "extra.md"}
    upload = {"file": ("extra.md", b"x", "text/markdown")}
    calls = {
        "view": browser.get(f"/skills/api/view?id={skill_id}"),
        "download": browser.get(f"/skills/api/download?id={skill_id}"),
        "update": browser.post(
            "/skills/api/update",
            json={
                "id": skill_id,
                "skill_md": f"---\nname: {SKILL}\ndescription: Changed.\n---\n\nNew.\n",
            },
        ),
        "resource": browser.post("/skills/api/resource", data=resource, files=upload),
        "resource_delete": browser.post(
            "/skills/api/resource/delete", json={"id": skill_id, "path": "notes.md"}
        ),
        "shares": browser.get(f"/skills/api/shares?id={skill_id}"),
        "share": browser.post(
            "/skills/api/share",
            json={"id": skill_id, "everyone": True, "role": "reader"},
        ),
        "unshare": browser.post("/skills/api/unshare", json={"id": skill_id, "everyone": True}),
        "transfer": browser.post(
            "/skills/api/transfer", json={"id": skill_id, "user_id": str(uuid.uuid4())}
        ),
        "delete": browser.post("/skills/api/delete", json={"id": skill_id}),
    }
    return {name: resp.status_code for name, resp in calls.items()}


class TestScoping:
    def test_another_users_unshared_skill_answers_404_on_every_route(
        self, people: dict[str, Person], skill_id: int
    ) -> None:
        for who in ("sam", "root"):
            statuses = _routes(people[who].browser, skill_id)
            assert statuses == dict.fromkeys(statuses, 404), (who, statuses)
            assert people[who].browser.get(f"/skills/api/view?name={SKILL}").status_code == 404
            assert f"shared:{SKILL}" not in people[who].skills()
        assert f"mine:{SKILL}" in people["ada"].skills()  # untouched

    def test_an_unknown_id_answers_404(self, people: dict[str, Person]) -> None:
        statuses = _routes(people["ada"].browser, 999999)
        assert statuses == dict.fromkeys(statuses, 404)


class TestRoles:
    def test_a_reader_sees_uses_and_downloads_only(
        self, people: dict[str, Person], skill_id: int
    ) -> None:
        assert _share(people["ada"], skill_id, user_id=people["rita"].warden_id, role="reader")
        statuses = _routes(people["rita"].browser, skill_id)
        assert statuses == {
            "view": 200,
            "download": 200,
            "update": 403,
            "resource": 403,
            "resource_delete": 403,
            "shares": 403,
            "share": 403,
            "unshare": 403,
            "transfer": 403,
            "delete": 403,
        }
        listed = people["rita"].skills()[f"shared:{SKILL}"]
        assert (listed["role"], listed["owner"], listed["can_edit"]) == (
            "reader",
            "ada@example.com",
            False,
        )

    def test_a_modifier_also_changes_content(
        self, people: dict[str, Person], skill_id: int
    ) -> None:
        assert _share(people["ada"], skill_id, user_id=people["max"].warden_id, role="modifier")
        statuses = _routes(people["max"].browser, skill_id)
        assert statuses == {
            "view": 200,
            "download": 200,
            "update": 200,
            "resource": 200,
            "resource_delete": 200,
            "shares": 403,
            "share": 403,
            "unshare": 403,
            "transfer": 403,
            "delete": 403,
        }
        body = people["ada"].browser.get(f"/skills/api/view?id={skill_id}").json()
        assert body["description"] == "Changed." and body["resources"] == ["extra.md"]
        assert people["max"].skills()[f"shared:{SKILL}"]["can_edit"] is True

    def test_the_owner_may_do_everything(self, people: dict[str, Person], skill_id: int) -> None:
        statuses = _routes(people["ada"].browser, skill_id)
        # The transfer names nobody real (400); the delete runs last.
        assert statuses == {
            "view": 200,
            "download": 200,
            "update": 200,
            "resource": 200,
            "resource_delete": 200,
            "shares": 200,
            "share": 200,
            "unshare": 200,
            "transfer": 400,
            "delete": 200,
        }
        assert f"mine:{SKILL}" not in people["ada"].skills()


class TestSharing:
    def test_share_change_and_remove_are_audited(
        self, client: TestClient, people: dict[str, Person], skill_id: int
    ) -> None:
        ada, rita = people["ada"], people["rita"]
        assert _share(ada, skill_id, user_id=rita.warden_id, role="reader").json() == {
            "status": "ok",
            "outcome": "added",
        }
        changed = _share(ada, skill_id, user_guid=rita.guid, role="modifier")
        assert changed.json()["outcome"] == "changed"
        assert _share(ada, skill_id, everyone=True, role="reader").status_code == 200
        shares = ada.browser.get(f"/skills/api/shares?id={skill_id}").json()
        assert shares["everyone"] == "reader"
        assert shares["people"] == [
            {"user_guid": rita.guid, "name": "rita@example.com", "role": "modifier"}
        ]
        summary = ada.skills()[f"mine:{SKILL}"]["shared"]
        assert summary == {"everyone": "reader", "people": 1}
        assert f"shared:{SKILL}" in people["sam"].skills()  # everyone

        removed = ada.browser.post(
            "/skills/api/unshare", json={"id": skill_id, "user_guid": rita.guid}
        )
        assert removed.status_code == 200
        assert (
            ada.browser.post(
                "/skills/api/unshare", json={"id": skill_id, "everyone": True}
            ).status_code
            == 200
        )
        assert f"shared:{SKILL}" not in rita.skills()

        shared = _rows(client, spark_audit.SKILL_SHARED)
        assert {r.resource_id for r in shared} == {str(skill_id)}
        assert len(shared) == 2
        assert len(_rows(client, spark_audit.SKILL_SHARE_CHANGED)) == 1
        assert len(_rows(client, spark_audit.SKILL_UNSHARED)) == 2

    def test_a_share_names_an_active_user_and_a_role(
        self, people: dict[str, Person], skill_id: int
    ) -> None:
        ada = people["ada"]
        assert _share(ada, skill_id, user_id=str(uuid.uuid4()), role="reader").status_code == 400
        assert _share(ada, skill_id, user_id=ada.warden_id, role="reader").status_code == 400
        assert _share(
            ada, skill_id, user_id=people["rita"].warden_id, role="owner"
        ).status_code == (400)
        assert _share(ada, skill_id, user_guid=people["sam"].guid, role="reader").status_code == (
            400
        )

    def test_transfer_keeps_the_former_owner_as_a_modifier_and_is_audited(
        self, client: TestClient, people: dict[str, Person], skill_id: int
    ) -> None:
        ada, rita = people["ada"], people["rita"]
        resp = ada.browser.post(
            "/skills/api/transfer", json={"id": skill_id, "user_id": rita.warden_id}
        )
        assert resp.status_code == 200, resp.text
        assert rita.skills()[f"mine:{SKILL}"]["role"] == "owner"
        mine_now = ada.skills()[f"shared:{SKILL}"]
        assert (mine_now["role"], mine_now["owner"]) == ("modifier", "rita@example.com")
        assert _routes(ada.browser, skill_id)["delete"] == 403
        rows = _rows(client, spark_audit.SKILL_TRANSFERRED)
        assert len(rows) == 1 and rows[0].resource_id == str(skill_id)
        # The new owner may remove the former owner's share.
        assert (
            rita.browser.post(
                "/skills/api/unshare", json={"id": skill_id, "user_guid": ada.guid}
            ).status_code
            == 200
        )
        assert f"shared:{SKILL}" not in ada.skills()

    def test_transfer_is_refused_when_the_new_owner_has_the_name(
        self, people: dict[str, Person], skill_id: int
    ) -> None:
        rita = people["rita"]
        rita.browser.post(
            "/skills/api/import",
            files={"file": ("s.zip", _zip(SKILL), "application/zip")},
        )
        resp = people["ada"].browser.post(
            "/skills/api/transfer", json={"id": skill_id, "user_id": rita.warden_id}
        )
        assert resp.status_code == 409

    def test_delete_is_audited(
        self, client: TestClient, people: dict[str, Person], skill_id: int
    ) -> None:
        assert _share(people["ada"], skill_id, everyone=True, role="reader").status_code == 200
        resp = people["ada"].browser.post("/skills/api/delete", json={"id": skill_id})
        assert resp.status_code == 200
        assert f"shared:{SKILL}" not in people["sam"].skills()
        rows = _rows(client, spark_audit.SKILL_DELETED)
        assert [r.resource_id for r in rows] == [str(skill_id)]


class TestPage:
    def test_three_sections_and_one_offer_per_name(
        self, people: dict[str, Person], skill_id: int
    ) -> None:
        rita = people["rita"]
        assert _share(people["ada"], skill_id, everyone=True, role="reader").status_code == 200
        rita.browser.post(
            "/skills/api/import",
            files={"file": ("s.zip", _zip(SKILL), "application/zip")},
        )
        listed = rita.skills()
        assert listed["system:built-in-charts"]["instance_enabled"] is True
        assert listed[f"mine:{SKILL}"]["offered"] is True
        assert listed[f"shared:{SKILL}"]["offered"] is False
        assert "another skill" in listed[f"shared:{SKILL}"]["note"]
        body = rita.browser.get("/skills/api/list").json()
        assert body["sharing"] is True and body["can_author"] is True
        assert body["can_switch_builtin"] is False
        assert people["root"].browser.get("/skills/api/list").json()["can_switch_builtin"] is True

    def test_an_auditor_may_not_import(self, client: TestClient) -> None:
        auditor = Person(client, "audit@example.com", AUDITOR)
        resp = auditor.browser.post(
            "/skills/api/import",
            files={"file": ("s.zip", _zip("audit-skill"), "application/zip")},
        )
        assert resp.status_code == 403

    def test_a_built_in_name_cannot_be_imported(self, people: dict[str, Person]) -> None:
        resp = people["ada"].browser.post(
            "/skills/api/import",
            files={"file": ("s.zip", _zip("built-in-charts"), "application/zip")},
        )
        assert resp.status_code == 400 and "built-in" in resp.json()["error"]

    def test_a_binary_resource_up_to_the_limit(
        self, people: dict[str, Person], skill_id: int
    ) -> None:
        ada = people["ada"].browser
        template = b"PK\x03\x04\x00" + b"\x00" * 1024
        resp = ada.post(
            "/skills/api/resource",
            data={"id": str(skill_id), "path": "templates/report.docx"},
            files={"file": ("report.docx", template, "application/octet-stream")},
        )
        assert resp.status_code == 200, resp.text
        archive = zipfile.ZipFile(
            io.BytesIO(ada.get(f"/skills/api/download?id={skill_id}").content)
        )
        assert archive.read(f"{SKILL}/templates/report.docx") == template


class TestUpgradeMove:
    def test_the_instance_folder_moves_to_the_earliest_administrator(
        self, client: TestClient, manager: SkillsManager, people: dict[str, Person]
    ) -> None:
        make_skill(manager.user_dir, "team-style", description="House style.")
        manager.reload()
        ada = people["ada"]
        listed = ada.skills()
        assert listed["shared:team-style"]["role"] == "reader"
        assert listed["shared:team-style"]["owner"] == "root@example.org"
        assert not (manager.user_dir / "team-style").exists()
        assert list(manager.user_dir.glob(".adopted-*/team-style/SKILL.md"))
        root = people["root"].skills()["mine:team-style"]
        assert root["shared"] == {"everyone": "reader", "people": 0}
        body = ada.browser.get("/skills/api/view?name=team-style")
        assert body.status_code == 200 and "Do it well." in body.json()["body"]
