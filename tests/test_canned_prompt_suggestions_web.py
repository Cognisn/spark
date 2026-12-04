"""The "Suggest canned prompts" preference and the proposal card's Save, through the real
app (SC16, SC17).

On a server (PostgreSQL, synthetic warden users): the preference is each user's own, on
by default, kept in ``user_preferences`` and read by the tools; its route is CSRF
protected and answers 401 signed out. The card's Save is the ordinary create route (a new
folder first when the card proposes one): the prompt is the user's own, nobody else
sees it, and the create is audited as any other.

In personal mode (SQLite): the preference is written to ``config.yaml`` and read back.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import psycopg
import pytest
import yaml
from fastapi.testclient import TestClient

from spark.canned_prompts import suggestions
from spark.identity import audit as spark_audit
from spark.identity.permissions import USER
from spark.mode import DatabaseSettings, Dialect
from spark.web.security import CSRF_HEADER
from tests.db_helpers import app_client
from tests.identity_web_helpers import server_client, write_config
from tests.test_canned_prompts_web import FETCH, Person, _all_prompts, _rows
from tests.web_helpers import sign_in

API = "/api/canned-prompts"
PREFERENCES = API + "/preferences"


# -- Server --------------------------------------------------------------------------------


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


@pytest.fixture
def people(client: TestClient) -> dict[str, Person]:
    return {
        "ada": Person(client, "ada@example.com", USER),
        "sam": Person(client, "sam@example.com", USER),
    }


def _on_for(client: TestClient, guid: str) -> bool:
    app: Any = client.app

    async def read() -> bool:
        return await suggestions.suggestions_on(app.state.database, guid, server=True)

    on: bool = client.portal.call(read)  # type: ignore[attr-defined]
    return on


@pytest.mark.postgres
class TestServer:
    def test_the_preference_is_each_users_own_and_on_by_default(
        self, client: TestClient, people: dict[str, Person]
    ) -> None:
        ada, sam = people["ada"], people["sam"]
        assert ada.browser.get(PREFERENCES).json() == {"suggest": True}
        resp = ada.browser.post(PREFERENCES, json={"suggest": False})
        assert resp.status_code == 200, resp.text
        assert ada.browser.get(PREFERENCES).json() == {"suggest": False}
        assert sam.browser.get(PREFERENCES).json() == {"suggest": True}
        # The tools read the same row
        assert _on_for(client, ada.guid) is False
        assert _on_for(client, sam.guid) is True
        assert ada.browser.post(PREFERENCES, json={"suggest": True}).status_code == 200
        assert _on_for(client, ada.guid) is True

    def test_the_preference_route_checks_its_input_csrf_and_session(
        self, client: TestClient, people: dict[str, Person]
    ) -> None:
        ada = people["ada"].browser
        for bad in ({"suggest": "no"}, {"suggest": 0}, {}, ["x"]):
            assert ada.post(PREFERENCES, json=bad).status_code == 400, bad
        token = ada.headers.pop(CSRF_HEADER)
        try:
            assert ada.post(PREFERENCES, json={"suggest": False}).status_code == 403
        finally:
            ada.headers[CSRF_HEADER] = token
        assert ada.get(PREFERENCES).json() == {"suggest": True}
        signed_out = client.get(PREFERENCES, headers=FETCH)
        assert signed_out.status_code == 401

    def test_save_from_the_card_creates_the_prompt_as_the_user_and_is_audited(
        self, client: TestClient, people: dict[str, Person]
    ) -> None:
        ada, sam = people["ada"], people["sam"]
        # What the card sends: the proposed new folder first, then the prompt in it.
        folder = ada.browser.post(f"{API}/folders", json={"name": "Weekly"})
        assert folder.status_code == 200, folder.text
        made = ada.browser.post(
            API,
            json={
                "title": "Weekly summary",
                "instructions": "Summarise this week's notes.",
                "folder_id": folder.json()["id"],
            },
        )
        assert made.status_code == 200, made.text
        prompt_id = int(made.json()["id"])
        mine = ada.listing()["mine"]
        assert [f["name"] for f in mine["folders"]] == ["Weekly"]
        assert [p["id"] for p in mine["folders"][0]["prompts"]] == [prompt_id]
        assert prompt_id not in {p["id"] for p in _all_prompts(sam.listing()["mine"])}
        assert sam.browser.get(f"{API}/{prompt_id}").status_code == 404
        rows = _rows(client, spark_audit.CANNED_PROMPT_CREATED)
        assert [r.resource_id for r in rows] == [str(prompt_id)]
        assert rows[0].actor == ada.warden_id
        assert "Summarise" not in str(rows[0].details)


# -- Personal mode -------------------------------------------------------------------------


class _Konfig:
    """konfig over a config.yaml file: reload() reads the file again."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.values: dict[str, Any] = {}

    def reload(self) -> None:
        self.values = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}

    def get(self, key: str, default: object = None, *, cast: type | None = None) -> object:
        if key == "interface.session_timeout_minutes":
            return 60
        node: Any = self.values
        for part in key.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node


@pytest.fixture()
def personal(
    sqlite_settings: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, Path]]:
    from spark.core import application
    from spark.instance_settings import accessor
    from spark.instance_settings.accessor import FileSettings
    from spark.web.server import create_app

    path = tmp_path / "config.yaml"
    path.write_text("interface:\n  theme: dark\n", encoding="utf-8")
    monkeypatch.setattr(application, "_get_config_path", lambda: path)
    konfig = _Konfig(path)
    konfig.reload()
    ctx = MagicMock()
    ctx.settings = konfig
    app = create_app(ctx, first_run=False)
    # What the lifespan installs in personal mode: the settings from config.yaml
    accessor.configure(FileSettings(konfig))
    try:
        with app_client(app, sqlite_settings) as test_client:
            app.state.user_guid = "local-user"
            sign_in(test_client)
            yield test_client, path
    finally:
        accessor.reset()


def test_personal_mode_keeps_the_preference_in_config_yaml(
    personal: tuple[TestClient, Path],
) -> None:
    client, path = personal
    assert client.get(PREFERENCES).json() == {"suggest": True}
    resp = client.post(PREFERENCES, json={"suggest": False})
    assert resp.status_code == 200, resp.text
    saved = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert saved["canned_prompts"] == {"suggest": False}
    assert saved["interface"] == {"theme": "dark"}, "other settings are kept"
    assert client.get(PREFERENCES).json() == {"suggest": False}
    assert client.post(PREFERENCES, json={"suggest": "off"}).status_code == 400
    assert client.post(PREFERENCES, json={"suggest": True}).status_code == 200
    assert client.get(PREFERENCES).json() == {"suggest": True}
