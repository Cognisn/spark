"""Canned prompts through the real app on a server (SC13, SC14), one PostgreSQL.

Synthetic users (example.com) sign in through warden: Ada owns a prompt, Rita and Max
are given it, Sam is a stranger and Root is the administrator. Every route answers 404
for another user's prompt or folder that is not shared with the caller, each role has
exactly its rights, the owner alone moves, deletes, shares, unshares and transfers (each
audited), System is changed by administrators only, folders nest and ask before a
non-empty one goes, and the list has the shape the chat drop-down reads. Every route is
CSRF protected and answers 401 signed out. Each refusal here was mutation-checked.
"""

from __future__ import annotations

import uuid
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
from spark.web.security import CSRF_HEADER
from tests.identity_web_helpers import (
    PUBLIC,
    another_client,
    make_user,
    server_client,
    sign_in,
    write_config,
)

pytestmark = pytest.mark.postgres

FETCH = {"Accept": "application/json"}
API = "/api/canned-prompts"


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
def client(tmp_path: Path, server_db: DatabaseSettings) -> Iterator[TestClient]:
    with server_client(write_config(tmp_path / "config.yaml"), server_db) as test_client:
        yield test_client


class Person:
    def __init__(self, client: TestClient, email: str, *roles: str) -> None:
        self.warden_id = str(make_user(client, email, *roles))
        self.browser = another_client(client)
        assert sign_in(self.browser, email).status_code == 303
        self.guid = str(self.browser.get("/auth/session", headers=FETCH).json()["user_guid"])
        self.email = email

    def listing(self) -> dict[str, Any]:
        resp = self.browser.get(API)
        assert resp.status_code == 200, resp.text
        body: dict[str, Any] = resp.json()
        return body

    def shared_ids(self) -> dict[int, dict[str, Any]]:
        shared = self.listing()["shared"]
        return {p["id"]: p for owner in shared["owners"] for p in owner["prompts"]}

    def mine_ids(self) -> set[int]:
        return {p["id"] for p in _all_prompts(self.listing()["mine"])}


def _all_prompts(section: dict[str, Any]) -> list[dict[str, Any]]:
    found = list(section["prompts"])
    stack = list(section["folders"])
    while stack:
        folder = stack.pop()
        found.extend(folder["prompts"])
        stack.extend(folder["folders"])
    return found


@pytest.fixture
def people(client: TestClient) -> dict[str, Person]:
    return {
        "root": Person(client, "root@example.org", ADMINISTRATOR),
        "ada": Person(client, "ada@example.com", USER),
        "rita": Person(client, "rita@example.com", USER),
        "max": Person(client, "max@example.com", USER),
        "sam": Person(client, "sam@example.com", USER),
    }


@pytest.fixture
def prompt_id(people: dict[str, Person]) -> int:
    resp = people["ada"].browser.post(
        API, json={"title": "Weekly summary", "instructions": "Summarise the week."}
    )
    assert resp.status_code == 200, resp.text
    return int(resp.json()["id"])


@pytest.fixture
def folder_id(people: dict[str, Person]) -> int:
    resp = people["ada"].browser.post(f"{API}/folders", json={"name": "Reports"})
    assert resp.status_code == 200, resp.text
    return int(resp.json()["id"])


def _share(person: Person, prompt_id: int, **payload: Any) -> Any:
    return person.browser.post(f"{API}/{prompt_id}/share", json=payload)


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


def _routes(browser: TestClient, prompt_id: int) -> dict[str, int]:
    """Every prompt route, called on ``prompt_id``: the status each answers."""
    calls = {
        "view": browser.get(f"{API}/{prompt_id}"),
        "edit": browser.patch(f"{API}/{prompt_id}", json={"instructions": "Changed."}),
        "move": browser.post(f"{API}/{prompt_id}/move", json={"folder_id": None}),
        "shares": browser.get(f"{API}/{prompt_id}/shares"),
        "share": browser.post(
            f"{API}/{prompt_id}/share", json={"everyone": True, "role": "reader"}
        ),
        "unshare": browser.post(f"{API}/{prompt_id}/unshare", json={"everyone": True}),
        "transfer": browser.post(
            f"{API}/{prompt_id}/transfer", json={"user_id": str(uuid.uuid4())}
        ),
        "delete": browser.delete(f"{API}/{prompt_id}"),
    }
    return {name: resp.status_code for name, resp in calls.items()}


def _folder_routes(browser: TestClient, folder_id: int) -> dict[str, int]:
    calls = {
        "create_in": browser.post(
            f"{API}/folders", json={"name": "Inside", "parent_id": folder_id}
        ),
        "prompt_in": browser.post(
            API, json={"title": "t", "instructions": "x", "folder_id": folder_id}
        ),
        "rename": browser.patch(f"{API}/folders/{folder_id}", json={"name": "Renamed"}),
        "move": browser.post(f"{API}/folders/{folder_id}/move", json={"parent_id": None}),
        "delete": browser.delete(f"{API}/folders/{folder_id}?contents=delete"),
    }
    return {name: resp.status_code for name, resp in calls.items()}


class TestSignedOutAndCsrf:
    def test_signed_out_answers_401(self, client: TestClient, prompt_id: int) -> None:
        stranger = another_client(client)
        for resp in (
            stranger.get(API, headers=FETCH),
            stranger.get(f"{API}/{prompt_id}", headers=FETCH),
            stranger.post(API, json={"title": "t", "instructions": "x"}, headers=FETCH),
        ):
            assert resp.status_code == 401, resp.text

    def test_a_write_without_the_csrf_token_is_refused(
        self, people: dict[str, Person], prompt_id: int, folder_id: int
    ) -> None:
        ada = people["ada"].browser
        token = ada.headers.pop(CSRF_HEADER)
        try:
            for resp in (
                ada.post(API, json={"title": "t", "instructions": "x"}),
                ada.patch(f"{API}/{prompt_id}", json={"title": "x"}),
                ada.delete(f"{API}/{prompt_id}"),
                ada.post(
                    f"{API}/{prompt_id}/share",
                    json={"everyone": True, "role": "reader"},
                ),
                ada.post(f"{API}/folders", json={"name": "x"}),
                ada.delete(f"{API}/folders/{folder_id}"),
            ):
                assert resp.status_code == 403, resp.text
        finally:
            ada.headers[CSRF_HEADER] = token
        assert ada.get(f"{API}/{prompt_id}").json()["title"] == "Weekly summary"
        assert ada.headers["Origin"] == PUBLIC


class TestScoping:
    def test_another_users_unshared_prompt_answers_404_on_every_route(
        self, people: dict[str, Person], prompt_id: int
    ) -> None:
        for who in ("sam", "root"):
            statuses = _routes(people[who].browser, prompt_id)
            assert statuses == dict.fromkeys(statuses, 404), (who, statuses)
            assert prompt_id not in people[who].shared_ids()
            assert prompt_id not in people[who].mine_ids()
        assert prompt_id in people["ada"].mine_ids()  # untouched

    def test_another_users_folder_answers_404_on_every_route(
        self, people: dict[str, Person], folder_id: int
    ) -> None:
        for who in ("sam", "root"):
            statuses = _folder_routes(people[who].browser, folder_id)
            assert statuses == dict.fromkeys(statuses, 404), (who, statuses)
        assert [f["id"] for f in people["ada"].listing()["mine"]["folders"]] == [folder_id]

    def test_an_unknown_id_answers_404(self, people: dict[str, Person]) -> None:
        statuses = _routes(people["ada"].browser, 999999)
        assert statuses == dict.fromkeys(statuses, 404)
        statuses = _folder_routes(people["ada"].browser, 999999)
        assert statuses == dict.fromkeys(statuses, 404)


class TestRoles:
    def test_a_reader_sees_only(
        self, people: dict[str, Person], prompt_id: int, folder_id: int
    ) -> None:
        ada = people["ada"].browser
        assert ada.post(f"{API}/{prompt_id}/move", json={"folder_id": folder_id}).status_code == 200
        assert ada.get(f"{API}/{prompt_id}").json()["folder_id"] == folder_id
        assert _share(people["ada"], prompt_id, user_id=people["rita"].warden_id, role="reader")
        # Ada's folder stays hers: the reader never learns where she keeps the prompt.
        assert people["rita"].browser.get(f"{API}/{prompt_id}").json()["folder_id"] is None
        statuses = _routes(people["rita"].browser, prompt_id)
        assert statuses == {
            "view": 200,
            "edit": 403,
            "move": 403,
            "shares": 403,
            "share": 403,
            "unshare": 403,
            "transfer": 403,
            "delete": 403,
        }
        listed = people["rita"].shared_ids()[prompt_id]
        assert (
            listed["role"],
            listed["owner"],
            listed["can_edit"],
            listed["can_manage"],
        ) == (
            "reader",
            "ada@example.com",
            False,
            False,
        )

    def test_a_modifier_also_edits(self, people: dict[str, Person], prompt_id: int) -> None:
        assert _share(people["ada"], prompt_id, user_id=people["max"].warden_id, role="modifier")
        statuses = _routes(people["max"].browser, prompt_id)
        assert statuses == {
            "view": 200,
            "edit": 200,
            "move": 403,
            "shares": 403,
            "share": 403,
            "unshare": 403,
            "transfer": 403,
            "delete": 403,
        }
        assert people["ada"].browser.get(f"{API}/{prompt_id}").json()["instructions"] == "Changed."
        assert people["max"].shared_ids()[prompt_id]["can_edit"] is True

    def test_the_owner_may_do_everything(self, people: dict[str, Person], prompt_id: int) -> None:
        statuses = _routes(people["ada"].browser, prompt_id)
        # The transfer names nobody real (400); the delete runs last.
        assert statuses == {
            "view": 200,
            "edit": 200,
            "move": 200,
            "shares": 200,
            "share": 200,
            "unshare": 200,
            "transfer": 400,
            "delete": 200,
        }
        assert prompt_id not in people["ada"].mine_ids()


class TestSystem:
    def test_administrators_alone_change_system(self, people: dict[str, Person]) -> None:
        sam, root = people["sam"].browser, people["root"].browser
        assert (
            sam.post(API, json={"title": "t", "instructions": "x", "system": True}).status_code
            == 403
        )
        assert sam.post(f"{API}/folders", json={"name": "Team", "system": True}).status_code == 403
        made = root.post(f"{API}/folders", json={"name": "Team", "system": True})
        assert made.status_code == 200, made.text
        team = int(made.json()["id"])
        created = root.post(
            API,
            json={
                "title": "House style",
                "instructions": "Use it.",
                "folder_id": team,
                "system": True,
            },
        )
        assert created.status_code == 200, created.text
        system_id = int(created.json()["id"])

        statuses = _routes(sam, system_id)
        assert statuses == {
            "view": 200,
            "edit": 403,
            "move": 403,
            "shares": 403,
            "share": 403,
            "unshare": 403,
            "transfer": 403,
            "delete": 403,
        }
        assert _folder_routes(sam, team) == {
            "create_in": 403,
            "prompt_in": 403,
            "rename": 403,
            "move": 403,
            "delete": 403,
        }
        listed = people["sam"].listing()
        assert listed["can_manage_system"] is False
        system_prompts = {p["id"]: p for p in _all_prompts(listed["system"])}
        assert system_prompts[system_id]["can_edit"] is False
        assert {f["name"] for f in listed["system"]["folders"]} == {"Examples", "Team"}

        # Administrators manage System but never share or transfer it.
        root_statuses = _routes(root, system_id)
        assert root_statuses == {
            "view": 200,
            "edit": 200,
            "move": 200,
            "shares": 403,
            "share": 403,
            "unshare": 403,
            "transfer": 403,
            "delete": 200,
        }
        assert people["root"].listing()["can_manage_system"] is True

    def test_the_shipped_examples_are_there_for_everyone(self, people: dict[str, Person]) -> None:
        (examples,) = people["sam"].listing()["system"]["folders"]
        assert examples["name"] == "Examples" and len(examples["prompts"]) == 3

    def test_an_auditor_reads_system_and_keeps_their_own(self, client: TestClient) -> None:
        auditor = Person(client, "audit@example.com", AUDITOR)
        assert len(_all_prompts(auditor.listing()["system"])) == 3
        resp = auditor.browser.post(API, json={"title": "Mine", "instructions": "x"})
        assert resp.status_code == 200


class TestSharing:
    def test_share_change_and_remove_are_audited(
        self, client: TestClient, people: dict[str, Person], prompt_id: int
    ) -> None:
        ada, rita = people["ada"], people["rita"]
        assert _share(ada, prompt_id, user_id=rita.warden_id, role="reader").json() == {
            "status": "ok",
            "outcome": "added",
        }
        changed = _share(ada, prompt_id, user_guid=rita.guid, role="modifier")
        assert changed.json()["outcome"] == "changed"
        assert _share(ada, prompt_id, everyone=True, role="reader").status_code == 200
        shares = ada.browser.get(f"{API}/{prompt_id}/shares").json()
        assert shares["everyone"] == "reader"
        assert shares["people"] == [
            {"user_guid": rita.guid, "name": "rita@example.com", "role": "modifier"}
        ]
        (mine,) = ada.listing()["mine"]["prompts"]
        assert mine["shared"] == {"everyone": "reader", "people": 1}
        assert prompt_id in people["sam"].shared_ids()  # everyone

        assert (
            ada.browser.post(
                f"{API}/{prompt_id}/unshare", json={"user_guid": rita.guid}
            ).status_code
            == 200
        )
        assert (
            ada.browser.post(f"{API}/{prompt_id}/unshare", json={"everyone": True}).status_code
            == 200
        )
        assert prompt_id not in rita.shared_ids()
        assert (
            ada.browser.post(f"{API}/{prompt_id}/unshare", json={"everyone": True}).status_code
            == 404
        )

        shared = _rows(client, spark_audit.CANNED_PROMPT_SHARED)
        assert {r.resource_id for r in shared} == {str(prompt_id)} and len(shared) == 2
        assert len(_rows(client, spark_audit.CANNED_PROMPT_SHARE_CHANGED)) == 1
        assert len(_rows(client, spark_audit.CANNED_PROMPT_UNSHARED)) == 2

    def test_a_share_names_an_active_user_and_a_role(
        self, people: dict[str, Person], prompt_id: int
    ) -> None:
        ada = people["ada"]
        assert _share(ada, prompt_id, user_id=str(uuid.uuid4()), role="reader").status_code == 400
        assert _share(ada, prompt_id, user_id=ada.warden_id, role="reader").status_code == 400
        assert (
            _share(ada, prompt_id, user_id=people["rita"].warden_id, role="owner").status_code
            == 400
        )
        assert _share(ada, prompt_id, user_guid=people["sam"].guid, role="reader").status_code == (
            400
        )

    def test_transfer_keeps_the_former_owner_as_a_modifier_and_is_audited(
        self,
        client: TestClient,
        people: dict[str, Person],
        prompt_id: int,
        folder_id: int,
    ) -> None:
        ada, rita = people["ada"], people["rita"]
        moved = ada.browser.post(f"{API}/{prompt_id}/move", json={"folder_id": folder_id})
        assert moved.status_code == 200
        resp = ada.browser.post(f"{API}/{prompt_id}/transfer", json={"user_id": rita.warden_id})
        assert resp.status_code == 200, resp.text
        (now_rita,) = rita.listing()["mine"]["prompts"]  # at the top level
        assert (now_rita["id"], now_rita["role"]) == (prompt_id, "owner")
        mine_now = ada.shared_ids()[prompt_id]
        assert (mine_now["role"], mine_now["owner"]) == ("modifier", "rita@example.com")
        assert _routes(ada.browser, prompt_id)["delete"] == 403
        rows = _rows(client, spark_audit.CANNED_PROMPT_TRANSFERRED)
        assert len(rows) == 1 and rows[0].resource_id == str(prompt_id)
        assert (
            rita.browser.post(
                f"{API}/{prompt_id}/unshare", json={"user_guid": ada.guid}
            ).status_code
            == 200
        )
        assert prompt_id not in ada.shared_ids()


class TestAudit:
    def test_create_edit_and_delete_are_audited_without_content(
        self, client: TestClient, people: dict[str, Person], prompt_id: int
    ) -> None:
        ada = people["ada"].browser
        assert ada.patch(f"{API}/{prompt_id}", json={"title": "Secret plan"}).status_code == 200
        assert ada.delete(f"{API}/{prompt_id}").status_code == 200
        for action in (
            spark_audit.CANNED_PROMPT_CREATED,
            spark_audit.CANNED_PROMPT_EDITED,
            spark_audit.CANNED_PROMPT_DELETED,
        ):
            rows = _rows(client, action)
            assert [r.resource_id for r in rows] == [str(prompt_id)], action
            assert "Secret plan" not in repr(rows) and "Summarise" not in repr(rows)


class TestFolders:
    def test_nesting_moving_and_the_depth_limit(
        self, people: dict[str, Person], folder_id: int, prompt_id: int
    ) -> None:
        ada = people["ada"].browser
        inner = ada.post(f"{API}/folders", json={"name": "Inner", "parent_id": folder_id}).json()
        innermost = ada.post(
            f"{API}/folders", json={"name": "Innermost", "parent_id": inner["id"]}
        ).json()
        too_deep = ada.post(f"{API}/folders", json={"name": "No", "parent_id": innermost["id"]})
        assert too_deep.status_code == 400 and "3 levels" in too_deep.json()["error"]
        assert ada.post(f"{API}/folders", json={"name": "reports"}).status_code == 409
        assert (
            ada.post(f"{API}/{prompt_id}/move", json={"folder_id": innermost["id"]}).status_code
            == 200
        )
        (top,) = people["ada"].listing()["mine"]["folders"]
        assert top["name"] == "Reports"
        assert top["folders"][0]["folders"][0]["prompts"][0]["id"] == prompt_id
        assert (
            ada.post(
                f"{API}/folders/{folder_id}/move", json={"parent_id": innermost["id"]}
            ).status_code
            == 400
        )
        renamed = ada.patch(f"{API}/folders/{inner['id']}", json={"name": "Middle"})
        assert renamed.status_code == 200

    def test_a_folder_with_prompts_asks_to_move_or_delete_them(
        self,
        client: TestClient,
        people: dict[str, Person],
        folder_id: int,
        prompt_id: int,
    ) -> None:
        ada = people["ada"].browser
        ada.post(f"{API}/{prompt_id}/move", json={"folder_id": folder_id})
        asked = ada.delete(f"{API}/folders/{folder_id}")
        assert asked.status_code == 409
        assert asked.json()["prompts"] == 1 and asked.json()["choices"] == [
            "move",
            "delete",
        ]
        assert ada.delete(f"{API}/folders/{folder_id}?contents=keep").status_code == 400
        moved = ada.delete(f"{API}/folders/{folder_id}?contents=move")
        assert moved.status_code == 200
        listing = people["ada"].listing()["mine"]
        assert listing["folders"] == [] and [p["id"] for p in listing["prompts"]] == [prompt_id]

        again = int(ada.post(f"{API}/folders", json={"name": "Again"}).json()["id"])
        ada.post(f"{API}/{prompt_id}/move", json={"folder_id": again})
        deleted = ada.delete(f"{API}/folders/{again}?contents=delete")
        assert deleted.status_code == 200 and deleted.json()["deleted_prompts"] == [prompt_id]
        assert people["ada"].mine_ids() == set()
        rows = _rows(client, spark_audit.CANNED_PROMPT_DELETED)
        assert [r.resource_id for r in rows] == [str(prompt_id)]


class TestPage:
    def test_the_page_and_the_navigation(self, people: dict[str, Person]) -> None:
        page = people["sam"].browser.get("/canned-prompts")
        assert page.status_code == 200
        assert "Canned prompts" in page.text and "/static/js/canned_prompts.js" in page.text
        assert 'href="/canned-prompts"' in people["sam"].browser.get("/skills").text

    def test_the_list_shape(self, people: dict[str, Person], prompt_id: int) -> None:
        body = people["ada"].listing()
        assert body["server"] is True and body["sharing"] is True
        assert body["limits"] == {
            "title": 200,
            "instructions": 20000,
            "folder_name": 100,
            "folder_depth": 3,
        }
        assert set(body) >= {"system", "mine", "shared"}
        (mine,) = body["mine"]["prompts"]
        assert {
            "id",
            "title",
            "instructions",
            "folder_id",
            "section",
            "role",
            "can_edit",
            "can_manage",
            "shared",
        } <= set(mine)
        assert (
            mine["section"],
            mine["role"],
            mine["can_edit"],
            mine["can_manage"],
        ) == (
            "mine",
            "owner",
            True,
            True,
        )
        assert body["shared"] == {"owners": []}
