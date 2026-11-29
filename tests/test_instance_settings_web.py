"""The settings pages and API in personal and server mode.

Guards under test: secrets never returned to the browser, secrets never written
to the database, administrator-only settings refused for a non-administrator,
unknown keys refused (and nothing written when any key in a request is refused).
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from konfig.settings.settings import Settings

from spark import mode
from spark.identity.access import WardenAccess
from spark.identity.permissions import ADMINISTRATOR, AUDITOR, POWER_USER, USER
from spark.instance_settings import access, accessor, audit, registry
from spark.mode import DatabaseSettings, Dialect, Mode, RuntimeSettings
from spark.web.server import attach_database, create_app
from tests.db_helpers import app_client
from tests.identity_helpers import AsIdentity, Holder, identity_for
from tests.web_helpers import sign_in

KEY = "sk-ant-web-test-dev-only"
OTHER = "brave-web-test-dev-only"


class MemorySecrets:
    def __init__(self, data: dict[str, str] | None = None) -> None:
        self.data = dict(data or {})

    def get(self, key: str) -> str | None:
        return self.data.get(key)

    def set(self, key: str, value: str) -> None:
        self.data[key] = value

    def delete(self, key: str) -> None:
        self.data.pop(key, None)

    def has(self, key: str) -> bool:
        return key in self.data

    def resolve_uri(self, value: str) -> str | None:
        if value.startswith("secret://"):
            return self.data.get(value[len("secret://") :])
        return value

    def list_keys(self) -> list[str]:
        return list(self.data)


class Ctx:
    def __init__(self, config: Path, secrets: MemorySecrets) -> None:
        self.settings = Settings(
            config_file=config,
            defaults={"interface": {"session_timeout_minutes": 60}},
        )
        self.secrets = secrets


class Deny:
    def is_administrator(self, request: Any) -> bool:
        return False

    def user_guid(self, request: Any) -> str:
        return "user-not-admin"


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    yield
    mode.reset()
    accessor.reset()
    access.reset()
    audit.set_audit_hook(None)


@pytest.fixture
def config_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "providers": {
                    "anthropic": {
                        "enabled": True,
                        "api_key": "secret://voice_elevenlabs_api_key",
                    }
                }
            }
        ),
        encoding="utf-8",
        newline="\n",
    )
    import spark.core.application as app_mod

    monkeypatch.setattr(app_mod, "_get_config_path", lambda: path)
    return path


@pytest.fixture
def store() -> MemorySecrets:
    return MemorySecrets({"voice_elevenlabs_api_key": KEY})


def _signed_in(client: TestClient) -> TestClient:
    sign_in(client)
    return client


INSTANCE_PAGES = ["/admin/settings", "/admin/tools", "/admin/security", "/admin/mail"]


def _page_keys(html: str) -> set[str]:
    import re

    # Form controls only (the page's scripts also mention data-key selectors).
    return set(re.findall(r'<(?:input|select|textarea|div)\s[^>]*?data-key="([^"$]+)"', html))


def _no_secret(resp: Any, *values: str) -> None:
    for value in values or (KEY, OTHER):
        assert value not in resp.text


# -- Personal mode ----------------------------------------------------------------------


@pytest.fixture
def personal(config_file: Path, store: MemorySecrets, sqlite_settings: Any) -> Iterator[Any]:
    mode.configure(RuntimeSettings(Mode.PERSONAL, sqlite_settings))
    app = create_app(Ctx(config_file, store))  # type: ignore[arg-type]
    with app_client(app, sqlite_settings) as client:
        yield _signed_in(client)


class TestPersonalPage:
    def test_one_page_as_today_with_every_section(self, personal: TestClient) -> None:
        resp = personal.get("/settings")
        assert resp.status_code == 200
        for title in ("Database", "Global Instructions", "Embedded Tools"):
            assert title in resp.text
        _no_secret(resp)

    def test_a_secret_shows_as_set_never_its_value(self, personal: TestClient) -> None:
        resp = personal.get("/settings")
        assert 'data-secret-set="true"' in resp.text
        _no_secret(resp)

    def test_every_field_on_the_page_is_registered(self, personal: TestClient) -> None:
        """Saving the page must never be refused for a key the page itself sent."""
        keys = _page_keys(personal.get("/settings").text)
        assert keys
        assert [k for k in keys if not registry.is_known(k)] == []

    def test_a_plain_text_secret_left_in_the_config_is_not_shown(
        self, personal: TestClient, config_file: Path
    ) -> None:
        """A 0.2 config could hold the web search keys as plain text."""
        raw = yaml.safe_load(config_file.read_text(encoding="utf-8"))
        raw["embedded_tools"] = {"web": {"search_engine": "brave", "brave_api_key": OTHER}}
        raw["embedded_tools"]["email"] = {"password": OTHER}
        config_file.write_text(yaml.safe_dump(raw), encoding="utf-8", newline="\n")
        personal.app.state.ctx.settings.reload()  # type: ignore[attr-defined]
        resp = personal.get("/settings")
        assert resp.status_code == 200
        _no_secret(resp)
        assert resp.text.count('data-secret-set="true"') >= 3

    def test_tool_secret_fields_carry_only_set_or_not_set(self) -> None:
        from spark.web.endpoints.settings import _build_tool_categories, _View

        status = {"embedded_tools.web.brave_api_key": True}
        # Every setting reads as a secret-like string, except the on/off switches,
        # which the page reads as booleans (setting_bool refuses other strings).
        on_off = (".enabled", ".require_approval", ".use_tls", ".archives.create")
        view = _View(lambda key, default: default if key.endswith(on_off) else OTHER, status)
        categories = _build_tool_categories(view)
        fields = [f for c in categories for f in c["extra_fields"] if f["type"] == "secret"]
        assert {f["key"] for f in fields} == {
            "embedded_tools.web.brave_api_key",
            "embedded_tools.web.google_api_key",
            "embedded_tools.web.bing_api_key",
            "embedded_tools.email.password",
        }
        assert all("value" not in f for f in fields)
        assert {f["key"]: f["has_value"] for f in fields} == {
            "embedded_tools.web.brave_api_key": True,
            "embedded_tools.web.google_api_key": False,
            "embedded_tools.web.bing_api_key": False,
            "embedded_tools.email.password": False,
        }

    def test_the_view_never_hands_a_secret_to_the_page_builders(self) -> None:
        from spark.web.endpoints.settings import _View

        view = _View(lambda key, default: OTHER, {"voice.elevenlabs.api_key": True})
        assert view.get("voice.elevenlabs.api_key") is None
        assert view.get("embedded_tools.email.password", "x") is None
        assert view.get("voice.engine") == OTHER
        assert view.is_secret_set("voice.elevenlabs.api_key") is True

    def test_reveal_endpoint_is_gone(self, personal: TestClient) -> None:
        resp = personal.get("/settings/api/reveal-secret?key=voice.elevenlabs.api_key")
        assert resp.status_code == 404
        _no_secret(resp)

    def test_preferences_page_redirects_to_the_one_page(self, personal: TestClient) -> None:
        resp = personal.get("/settings/preferences", follow_redirects=False)
        assert resp.status_code == 303
        assert resp.headers["location"] == "/settings"

    def test_server_endpoints_refused(self, personal: TestClient) -> None:
        assert personal.post("/settings/api/instance", json={}).status_code == 409
        assert personal.post("/settings/api/preferences", json={}).status_code == 409


class TestPersonalSave:
    def test_secret_goes_to_the_keychain_and_the_config_keeps_a_reference(
        self, personal: TestClient, config_file: Path, store: MemorySecrets
    ) -> None:
        resp = personal.post("/settings/api/save", json={"embedded_tools.web.brave_api_key": OTHER})
        assert resp.status_code == 200
        _no_secret(resp)
        assert store.data["embedded_tools_web_brave_api_key"] == OTHER
        text = config_file.read_text(encoding="utf-8")
        assert OTHER not in text
        saved = yaml.safe_load(text)
        assert saved["embedded_tools"]["web"]["brave_api_key"] == (
            "secret://embedded_tools_web_brave_api_key"
        )

    def test_database_url_saved_as_database_url(
        self, personal: TestClient, store: MemorySecrets, config_file: Path
    ) -> None:
        url = "postgresql://spark:pw-web-dev-only@db.example.com/spark"
        resp = personal.post("/settings/api/save", json={"database.url": url})
        assert resp.status_code == 200
        assert store.data["database_url"] == url
        assert "url" not in store.data
        assert yaml.safe_load(config_file.read_text(encoding="utf-8"))["database"]["url"] == (
            "secret://database_url"
        )

    def test_an_empty_secret_leaves_the_stored_one(
        self, personal: TestClient, store: MemorySecrets
    ) -> None:
        resp = personal.post("/settings/api/save", json={"voice.elevenlabs.api_key": ""})
        assert resp.status_code == 200
        assert store.data["voice_elevenlabs_api_key"] == KEY

    def test_values_are_coerced(self, personal: TestClient, config_file: Path) -> None:
        resp = personal.post(
            "/settings/api/save",
            json={
                "voice.elevenlabs.monthly_character_cap": "500",
                "embedded_tools.email.use_tls": "false",
                "embedded_tools.system_commands.blocked_commands": "rm, reboot",
            },
        )
        assert resp.status_code == 200
        saved = yaml.safe_load(config_file.read_text(encoding="utf-8"))
        assert saved["voice"]["elevenlabs"]["monthly_character_cap"] == 500
        assert saved["embedded_tools"]["email"]["use_tls"] is False
        assert saved["embedded_tools"]["system_commands"]["blocked_commands"] == ["rm", "reboot"]

    def test_unknown_keys_refused_and_nothing_written(
        self, personal: TestClient, config_file: Path
    ) -> None:
        before = config_file.read_text(encoding="utf-8")
        resp = personal.post(
            "/settings/api/save", json={"voice.engine": "elevenlabs", "database.type": "mysql"}
        )
        assert resp.status_code == 400
        assert resp.json()["keys"] == ["database.type"]
        assert config_file.read_text(encoding="utf-8") == before

    def test_invalid_value_refused_and_nothing_written(
        self, personal: TestClient, config_file: Path, store: MemorySecrets
    ) -> None:
        before = config_file.read_text(encoding="utf-8")
        resp = personal.post(
            "/settings/api/save",
            json={"embedded_tools.web.brave_api_key": OTHER, "voice.engine": "telegraph"},
        )
        assert resp.status_code == 400
        assert config_file.read_text(encoding="utf-8") == before
        assert "embedded_tools_web_brave_api_key" not in store.data
        _no_secret(resp)

    def test_secret_status(self, personal: TestClient) -> None:
        resp = personal.get("/settings/api/secrets")
        assert resp.status_code == 200
        status = resp.json()
        assert status["voice.elevenlabs.api_key"] is True
        assert status["embedded_tools.web.brave_api_key"] is False
        _no_secret(resp)

    def test_clear_secret(self, personal: TestClient, store: MemorySecrets) -> None:
        resp = personal.post(
            "/settings/api/secrets/clear", json={"key": "voice.elevenlabs.api_key"}
        )
        assert resp.status_code == 200
        assert "voice_elevenlabs_api_key" not in store.data

    def test_clear_refuses_a_non_secret_key(self, personal: TestClient) -> None:
        resp = personal.post("/settings/api/secrets/clear", json={"key": "voice.engine"})
        assert resp.status_code == 400


# -- Server mode --------------------------------------------------------------------------


@pytest.fixture
def server_db(pg_url: str) -> DatabaseSettings:
    return DatabaseSettings(Dialect.POSTGRESQL, url=pg_url)


@pytest.fixture
def signed_in_as() -> Holder:
    """Who the server's requests come from: an administrator unless a test changes it."""
    return Holder(identity_for(ADMINISTRATOR, user_guid="admin-guid"))


@pytest.fixture
def server(
    config_file: Path, store: MemorySecrets, server_db: DatabaseSettings, signed_in_as: Holder
) -> Iterator[Any]:
    mode.configure(RuntimeSettings(Mode.SERVER, server_db))
    app = create_app(Ctx(config_file, store))  # type: ignore[arg-type]
    # Stands in for the sign-in layer, which sets request.state.identity.
    app.add_middleware(AsIdentity, holder=signed_in_as)
    attach_database(app, server_db, True)
    # psycopg's async driver needs the Selector loop on Windows; the portal's loop too.
    options = {"loop_factory": asyncio.SelectorEventLoop} if sys.platform == "win32" else {}
    with TestClient(app, backend_options=options) as client:
        yield _signed_in(client)


def _rows(client: TestClient) -> list[str]:
    """Every value in SPARK's settings tables, as text."""
    sync_db = client.app.state.sync_db  # type: ignore[attr-defined]
    rows = sync_db.fetch_all("SELECT key, value, updated_by FROM instance_settings")
    rows += sync_db.fetch_all("SELECT user_guid, key, value FROM user_preferences")
    return [str(v) for row in rows for v in row.values()]


@pytest.mark.postgres
class TestServerPages:
    def test_administrator_gets_the_instance_pages(self, server: TestClient) -> None:
        assert "Instance settings" in server.get("/admin/settings").text
        for path in INSTANCE_PAGES:
            resp = server.get(path)
            assert resp.status_code == 200, path
            # Model connections replaced the providers section (M3).
            assert "LLM Providers" not in resp.text
            assert 'data-key="conversation.global_instructions"' not in resp.text  # a preference
            assert 'data-key="mode"' not in resp.text  # start-up configuration, not editable here
            _no_secret(resp)

    def test_instance_page_fields_are_instance_settings(self, server: TestClient) -> None:
        keys: set[str] = set()
        for path in INSTANCE_PAGES:
            keys |= _page_keys(server.get(path).text)
        assert keys
        assert {registry.spec(k).scope for k in keys} == {registry.Scope.INSTANCE}

    def test_preferences_page_fields_are_preferences(self, server: TestClient) -> None:
        keys = _page_keys(server.get("/account/preferences").text)
        assert {registry.spec(k).scope for k in keys} == {registry.Scope.USER}

    def test_non_administrator_is_sent_to_preferences(self, server: TestClient) -> None:
        access.set_access_check(Deny())
        resp = server.get("/settings", follow_redirects=False)
        assert resp.status_code == 303
        assert resp.headers["location"] == "/account/preferences"
        for path in INSTANCE_PAGES:
            assert server.get(path, follow_redirects=False).status_code == 403, path

    def test_preferences_page(self, server: TestClient) -> None:
        access.set_access_check(Deny())
        resp = server.get("/account/preferences")
        assert resp.status_code == 200
        assert 'data-key="conversation.global_instructions"' in resp.text
        assert 'data-key="default_model.model_id"' in resp.text
        assert 'data-key="interface.theme"' in resp.text
        assert "LLM Providers" not in resp.text
        _no_secret(resp)

    def test_personal_save_endpoint_refused(self, server: TestClient, config_file: Path) -> None:
        before = config_file.read_text(encoding="utf-8")
        resp = server.post("/settings/api/save", json={"voice.engine": "elevenlabs"})
        assert resp.status_code == 409
        assert config_file.read_text(encoding="utf-8") == before


@pytest.mark.postgres
class TestServerInstanceSave:
    def test_plain_settings_go_to_the_database(self, server: TestClient) -> None:
        resp = server.post(
            "/settings/api/instance",
            json={"voice.engine": "elevenlabs", "conversation.max_tool_iterations": "7"},
        )
        assert resp.status_code == 200
        assert accessor.get("voice.engine") == "elevenlabs"
        assert accessor.get("conversation.max_tool_iterations") == 7
        assert '"elevenlabs"' in _rows(server)

    def test_secrets_go_to_konfig_and_never_to_the_database(
        self, server: TestClient, store: MemorySecrets
    ) -> None:
        resp = server.post(
            "/settings/api/instance",
            json={"embedded_tools.web.brave_api_key": OTHER, "voice.engine": "elevenlabs"},
        )
        assert resp.status_code == 200
        _no_secret(resp)
        assert store.data["embedded_tools_web_brave_api_key"] == OTHER
        assert all(OTHER not in value for value in _rows(server))
        assert all(KEY not in value for value in _rows(server))

    def test_non_administrator_refused_and_nothing_written(
        self, server: TestClient, store: MemorySecrets
    ) -> None:
        access.set_access_check(Deny())
        resp = server.post(
            "/settings/api/instance",
            json={"voice.engine": "elevenlabs", "embedded_tools.web.brave_api_key": OTHER},
        )
        assert resp.status_code == 403
        assert _rows(server) == []
        assert "embedded_tools_web_brave_api_key" not in store.data

    def test_unknown_key_refused_and_nothing_written(self, server: TestClient) -> None:
        resp = server.post(
            "/settings/api/instance", json={"voice.engine": "elevenlabs", "nope.nope": 1}
        )
        assert resp.status_code == 400
        assert resp.json()["keys"] == ["nope.nope"]
        assert _rows(server) == []

    def test_the_internal_marker_is_refused_and_not_listed(self, server: TestClient) -> None:
        resp = server.post("/settings/api/instance", json={"bootstrap.bedrock.seeded": True})
        assert resp.status_code == 400
        assert resp.json()["keys"] == ["bootstrap.bedrock.seeded"]
        assert _rows(server) == []
        for path in INSTANCE_PAGES:
            assert "bootstrap.bedrock.seeded" not in server.get(path).text

    def test_preference_and_startup_keys_refused_on_the_instance_endpoint(
        self, server: TestClient
    ) -> None:
        for payload in ({"interface.theme": "light"}, {"mode": "personal"}):
            resp = server.post("/settings/api/instance", json=payload)
            assert resp.status_code == 400
        assert _rows(server) == []

    @pytest.mark.parametrize(
        "payload",
        [
            {"embedded_tools.system_commands.enabled": True},
            {"embedded_tools.filesystem.allowed_paths": "/srv"},
            {"embedded_tools.email.password": OTHER, "voice.engine": "elevenlabs"},
            {"embedded_tools": {"system_commands": {"enabled": True}}},
            {"embedded_tools.tool_results.files": "mark"},
            {"embedded_tools.tool_results.commands": "withhold"},
        ],
    )
    def test_local_tool_settings_refused_and_nothing_written(
        self, server: TestClient, store: MemorySecrets, payload: dict[str, Any]
    ) -> None:
        """A server does not offer the local-only tools (A6), so an administrator cannot configure them."""
        resp = server.post("/settings/api/instance", json=payload)
        assert resp.status_code == 403
        assert "server mode" in resp.json()["detail"]
        assert _rows(server) == []
        assert "embedded_tools_email_password" not in store.data

    def test_instance_page_has_no_local_tool_fields(self, server: TestClient) -> None:
        for path in INSTANCE_PAGES:
            resp = server.get(path)
            assert resp.status_code == 200, path
            for key in (
                "embedded_tools.system_commands",
                "embedded_tools.email.host",
                "embedded_tools.filesystem.allowed_paths",
            ):
                assert key not in resp.text, (path, key)

    def test_secret_status_and_clear_are_administrator_only(
        self, server: TestClient, store: MemorySecrets
    ) -> None:
        resp = server.get("/settings/api/secrets")
        assert resp.status_code == 200
        assert resp.json()["voice.elevenlabs.api_key"] is True
        _no_secret(resp)
        access.set_access_check(Deny())
        assert server.get("/settings/api/secrets").status_code == 403
        resp = server.post("/settings/api/secrets/clear", json={"key": "voice.elevenlabs.api_key"})
        assert resp.status_code == 403
        assert store.data["voice_elevenlabs_api_key"] == KEY


@pytest.mark.postgres
class TestServerPreferences:
    def test_any_user_saves_their_own_preferences(self, server: TestClient) -> None:
        access.set_access_check(Deny())
        resp = server.post(
            "/settings/api/preferences",
            json={"interface.theme": "light", "conversation.global_instructions": "Be brief."},
        )
        assert resp.status_code == 200
        rows = server.app.state.sync_db.fetch_all(  # type: ignore[attr-defined]
            "SELECT user_guid, key FROM user_preferences ORDER BY key"
        )
        assert [(r["user_guid"], r["key"]) for r in rows] == [
            ("user-not-admin", "conversation.global_instructions"),
            ("user-not-admin", "interface.theme"),
        ]

    def test_instance_and_secret_keys_refused(self, server: TestClient) -> None:
        for payload in (
            {"voice.engine": "elevenlabs"},
            {"voice.elevenlabs.api_key": KEY},
            {"nope.nope": 1},
        ):
            resp = server.post("/settings/api/preferences", json=payload)
            assert resp.status_code == 400
            _no_secret(resp)
        assert _rows(server) == []


# -- Server mode: warden roles (A5, D32) -------------------------------------------------

ROLES = [ADMINISTRATOR, AUDITOR, POWER_USER, USER]


@pytest.mark.postgres
class TestServerRoles:
    """With warden's access check installed, only spark.settings.instance administers the instance."""

    def test_a_server_runs_on_warden_access(self, server: TestClient) -> None:
        assert isinstance(access.access_check(), WardenAccess)

    @pytest.mark.parametrize("role", ROLES)
    def test_instance_settings(
        self, server: TestClient, signed_in_as: Holder, store: MemorySecrets, role: str
    ) -> None:
        signed_in_as.identity = identity_for(role, user_guid=f"{role}-guid")
        resp = server.post(
            "/settings/api/instance",
            json={"voice.engine": "elevenlabs", "embedded_tools.web.brave_api_key": OTHER},
        )
        if role == ADMINISTRATOR:
            assert resp.status_code == 200
            assert accessor.get("voice.engine") == "elevenlabs"
            assert store.data["embedded_tools_web_brave_api_key"] == OTHER
            rows = server.app.state.sync_db.fetch_all(  # type: ignore[attr-defined]
                "SELECT updated_by FROM instance_settings"
            )
            assert {r["updated_by"] for r in rows} == {"administrator-guid"}
        else:
            assert resp.status_code == 403
            assert _rows(server) == []
            assert "embedded_tools_web_brave_api_key" not in store.data
        _no_secret(resp)

    @pytest.mark.parametrize("role", ROLES)
    def test_secret_status(self, server: TestClient, signed_in_as: Holder, role: str) -> None:
        signed_in_as.identity = identity_for(role)
        resp = server.get("/settings/api/secrets")
        assert resp.status_code == (200 if role == ADMINISTRATOR else 403)
        _no_secret(resp)

    @pytest.mark.parametrize("role", ROLES)
    def test_clear_secret(
        self, server: TestClient, signed_in_as: Holder, store: MemorySecrets, role: str
    ) -> None:
        signed_in_as.identity = identity_for(role)
        resp = server.post("/settings/api/secrets/clear", json={"key": "voice.elevenlabs.api_key"})
        if role == ADMINISTRATOR:
            assert resp.status_code == 200
            assert "voice_elevenlabs_api_key" not in store.data
        else:
            assert resp.status_code == 403
            assert store.data["voice_elevenlabs_api_key"] == KEY

    @pytest.mark.parametrize("role", ROLES)
    def test_settings_page(self, server: TestClient, signed_in_as: Holder, role: str) -> None:
        signed_in_as.identity = identity_for(role)
        resp = server.get("/settings", follow_redirects=False)
        page = server.get("/admin/settings", follow_redirects=False)
        if role == ADMINISTRATOR:
            assert resp.status_code == 307
            assert resp.headers["location"] == "/admin/settings"
            assert page.status_code == 200
            assert "Instance settings" in page.text
        else:
            assert resp.status_code == 303
            assert resp.headers["location"] == "/account/preferences"
            assert page.status_code == 403

    @pytest.mark.parametrize("role", ROLES)
    def test_every_role_saves_its_own_preferences(
        self, server: TestClient, signed_in_as: Holder, role: str
    ) -> None:
        signed_in_as.identity = identity_for(role, user_guid=f"{role}-guid")
        resp = server.post("/settings/api/preferences", json={"interface.theme": "light"})
        assert resp.status_code == 200
        rows = server.app.state.sync_db.fetch_all(  # type: ignore[attr-defined]
            "SELECT user_guid FROM user_preferences"
        )
        assert [r["user_guid"] for r in rows] == [f"{role}-guid"]

    def test_no_signed_in_user_is_refused_everything(
        self, server: TestClient, signed_in_as: Holder, store: MemorySecrets
    ) -> None:
        signed_in_as.identity = None
        assert server.post("/settings/api/instance", json={"voice.engine": "x"}).status_code == 403
        assert server.get("/settings/api/secrets").status_code == 403
        assert (
            server.post(
                "/settings/api/secrets/clear", json={"key": "voice.elevenlabs.api_key"}
            ).status_code
            == 403
        )
        assert (
            server.post("/settings/api/preferences", json={"interface.theme": "light"}).status_code
            == 403
        )
        assert _rows(server) == []
        assert store.data["voice_elevenlabs_api_key"] == KEY
