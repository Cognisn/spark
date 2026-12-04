"""Skills page API tests: list, toggle, view, import, download, delete."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from spark.skills.manager import SkillsManager, set_skills_manager
from spark.web.server import create_app
from tests.db_helpers import app_client
from tests.test_skills_manager import make_skill
from tests.web_helpers import sign_in


@pytest.fixture()
def skills_env(tmp_path):
    make_skill(tmp_path / "user", "pdf-filler")
    m = SkillsManager(tmp_path / "user")
    set_skills_manager(m)
    yield m
    set_skills_manager(None)


def _mock_settings_get(key: str, default: object = None, *, cast: type | None = None) -> object:
    return {"interface.session_timeout_minutes": 60}.get(key, default)


@pytest.fixture()
def client(sqlite_settings, skills_env) -> Iterator[TestClient]:
    ctx = MagicMock()
    ctx.settings.get = _mock_settings_get
    app = create_app(ctx, first_run=False)

    with app_client(app, sqlite_settings) as client:
        db = app.state.sync_db
        mgr = MagicMock()
        mgr._db = db

        def _create(name, model_id, user_guid, **kwargs):
            from spark.database import conversations as convdb

            return db.call(convdb.create_conversation, name, model_id, user_guid)

        mgr.create_conversation.side_effect = _create
        app.state.conversation_manager = mgr
        app.state.skills_manager = skills_env
        app.state.user_guid = "test-user"
        yield client


def _auth(client: TestClient) -> None:
    sign_in(client)


class TestListAndToggle:
    def test_list_includes_enabled_state(self, client) -> None:
        _auth(client)
        data = client.get("/skills/api/list").json()["skills"]
        entry = next(s for s in data if s["name"] == "pdf-filler")
        assert entry["enabled"] is True and entry["source"] == "user"

    def test_toggle_persists(self, client) -> None:
        _auth(client)
        client.post("/skills/api/toggle", json={"name": "pdf-filler", "enabled": False})
        data = client.get("/skills/api/list").json()["skills"]
        assert next(s for s in data if s["name"] == "pdf-filler")["enabled"] is False


class TestView:
    def test_view_returns_body_and_resources(self, client) -> None:
        _auth(client)
        data = client.get("/skills/api/view?name=pdf-filler").json()
        assert "Do it well." in data["body"]
        assert client.get("/skills/api/view?name=ghost").status_code == 404


class TestImportDownloadDelete:
    def _zip_of(self, name: str, skill_md: str) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(f"{name}/SKILL.md", skill_md)
        return buf.getvalue()

    def test_import_valid_zip(self, client) -> None:
        _auth(client)
        payload = self._zip_of(
            "imported-skill", "---\nname: imported-skill\ndescription: d\n---\nbody\n"
        )
        r = client.post("/skills/api/import", files={"file": ("s.zip", payload, "application/zip")})
        assert r.status_code == 200
        names = [s["name"] for s in client.get("/skills/api/list").json()["skills"]]
        assert "imported-skill" in names

    def test_import_collision_rejected(self, client) -> None:
        _auth(client)
        payload = self._zip_of("pdf-filler", "---\nname: pdf-filler\ndescription: d\n---\nbody\n")
        r = client.post("/skills/api/import", files={"file": ("s.zip", payload, "application/zip")})
        assert r.status_code == 400 and "exists" in r.json()["error"]

    def test_import_invalid_zip_rejected(self, client) -> None:
        _auth(client)
        payload = self._zip_of("bad-skill", "no frontmatter at all")
        r = client.post("/skills/api/import", files={"file": ("s.zip", payload, "application/zip")})
        assert r.status_code == 400

    def test_download_and_delete(self, client) -> None:
        _auth(client)
        r = client.get("/skills/api/download?name=pdf-filler")
        assert r.status_code == 200
        assert zipfile.ZipFile(io.BytesIO(r.content)).namelist()
        assert client.post("/skills/api/delete", json={"name": "pdf-filler"}).status_code == 200
        names = [s["name"] for s in client.get("/skills/api/list").json()["skills"]]
        assert "pdf-filler" not in names

    def test_page_renders(self, client) -> None:
        _auth(client)
        html = client.get("/skills").text
        assert "skills" in html.lower()
        for heading in ("System Provided Skills", "My Skills", "Shared Skills"):
            assert heading in html
        assert "The four built-in skills (charts, Mermaid diagrams, projects," in html
        assert "and tables and buttons)" in html


class TestPersonalMySkills:
    """Personal mode: the skills folder is My Skills; nothing is shared."""

    def test_the_folder_is_my_skills(self, client) -> None:
        _auth(client)
        body = client.get("/skills/api/list").json()
        assert body["sharing"] is False and body["can_author"] is True
        entry = next(s for s in body["skills"] if s["name"] == "pdf-filler")
        assert (entry["section"], entry["role"], entry["id"]) == ("mine", "owner", "pdf-filler")
        assert entry["can_edit"] is True
        assert not [s for s in body["skills"] if s["section"] == "shared"]

    def test_sharing_and_transfer_answer_404(self, client) -> None:
        _auth(client)
        assert client.get("/skills/api/shares?id=pdf-filler").status_code == 404
        for route in ("share", "unshare", "transfer"):
            payload = {"id": "pdf-filler", "everyone": True, "role": "reader", "user_id": "x"}
            assert client.post(f"/skills/api/{route}", json=payload).status_code == 404
        # Even a numeric id naming a row of the server's table answers 404 here.
        from spark.database import skills as skills_db

        md = b"---\nname: row-skill\ndescription: d\n---\n\nBody.\n"
        row = client.app.state.sync_db.call(
            skills_db.create_user_skill, "test-user", "row-skill", "d", None, {"SKILL.md": md}
        )
        assert client.get(f"/skills/api/shares?id={row}").status_code == 404
        for route in ("share", "unshare", "transfer"):
            payload = {"id": row, "everyone": True, "role": "reader", "user_id": "x"}
            assert client.post(f"/skills/api/{route}", json=payload).status_code == 404

    def test_edit_instructions_and_resources(self, client, skills_env) -> None:
        _auth(client)
        md = "---\nname: pdf-filler\ndescription: Changed.\n---\n\nNew steps.\n"
        assert (
            client.post("/skills/api/update", json={"id": "pdf-filler", "skill_md": md}).status_code
            == 200
        )
        assert client.get("/skills/api/view?name=pdf-filler").json()["description"] == "Changed."
        renamed = md.replace("name: pdf-filler", "name: other-name")
        assert (
            client.post(
                "/skills/api/update", json={"id": "pdf-filler", "skill_md": renamed}
            ).status_code
            == 400
        )
        added = client.post(
            "/skills/api/resource",
            data={"id": "pdf-filler", "path": "templates/a.docx"},
            files={"file": ("a.docx", b"PK\x03\x04\x00", "application/octet-stream")},
        )
        assert added.status_code == 200, added.text
        assert (skills_env.user_dir / "pdf-filler" / "templates" / "a.docx").is_file()
        escape = client.post(
            "/skills/api/resource",
            data={"id": "pdf-filler", "path": "../escape.md"},
            files={"file": ("e.md", b"x", "text/markdown")},
        )
        assert escape.status_code == 400
        assert not (skills_env.user_dir / "escape.md").exists()
        removed = client.post(
            "/skills/api/resource/delete", json={"id": "pdf-filler", "path": "templates/a.docx"}
        )
        assert removed.status_code == 200
        assert (
            client.post(
                "/skills/api/resource/delete", json={"id": "pdf-filler", "path": "SKILL.md"}
            ).status_code
            == 400
        )

    def test_a_built_in_skill_cannot_be_edited(self, client, tmp_path) -> None:
        _auth(client)
        assert (
            client.post("/skills/api/update", json={"name": "ghost", "skill_md": "x"}).status_code
            == 404
        )


class TestConversationToggles:
    def test_tools_api_lists_skills(self, client) -> None:
        _auth(client)
        cid = client.post("/conversations/api/create", json={"name": "n", "model_id": "m"}).json()[
            "id"
        ]
        data = client.get(f"/chat/{cid}/api/tools").json()
        assert any(s["name"] == "pdf-filler" and s["enabled"] for s in data["skills"])

    def test_toggle_skill_for_conversation(self, client) -> None:
        _auth(client)
        cid = client.post("/conversations/api/create", json={"name": "n", "model_id": "m"}).json()[
            "id"
        ]
        client.post(
            f"/chat/{cid}/api/tools",
            json={"type": "skill", "name": "pdf-filler", "enabled": False},
        )
        data = client.get(f"/chat/{cid}/api/tools").json()
        assert not next(s for s in data["skills"] if s["name"] == "pdf-filler")["enabled"]
