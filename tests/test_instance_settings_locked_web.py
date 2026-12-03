"""Locked keys on every settings page and API, server mode on PostgreSQL (MP13).

Guards under test: no settings route shows a locked key's value, control or secret
status; every write naming a locked key is refused 403 for every role,
administrators included, audited, and writes nothing; the pages show "Managed by
your provider" instead; unlocked keys and personal mode are unchanged.

:data:`ROUTES` lists every settings-area route with what it does for a locked key;
a route added to the settings area without being listed (and so without its guard
being checked here) fails :meth:`TestEveryRoute.test_every_settings_route_is_listed`.
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import pkgutil
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi import APIRouter
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

import spark.web.endpoints
from spark import mode
from spark.identity.permissions import ADMINISTRATOR, AUDITOR, POWER_USER, USER
from spark.instance_settings import access, accessor, audit, locks, registry
from spark.mode import DatabaseSettings, Dialect, Mode, RuntimeSettings
from spark.web.endpoints.settings import ADMIN_PAGES, PREFERENCES_PATH
from spark.web.server import attach_database, create_app
from tests.db_helpers import app_client
from tests.identity_helpers import AsIdentity, Holder, identity_for
from tests.test_instance_settings_web import Ctx, MemorySecrets
from tests.web_helpers import sign_in

MANAGED = "Managed by your provider"

#: The deployment's lock in these tests: a whole page section (mail), a whole tool
#: category (web search), part of a group (conversation limits, ElevenLabs) and
#: part of a tool category (documents). The mail section's three groups are locked by
#: one exact key and two group prefixes.
LOCK = [
    "mail.transport",
    "mail.smtp.*",
    "mail.ses.*",
    "embedded_tools.web.*",
    "conversation.max_tool_iterations",
    "voice.elevenlabs.model_id",
    "embedded_tools.documents.mode",
    "embedded_tools.archives.enabled",
]

#: The deployment's values: each distinctive, so a leak is found by searching for it.
DEPLOYMENT: dict[str, Any] = {
    "mail": {
        "smtp": {
            "host": "smtp.locked.example.com",
            "port": 2526,
            "tls": "implicit",
            "sender_address": "spark-locked@example.com",
            "sender_name": "Provider Mail Locked",
            "username": "provider-user-locked",
            "password": "secret://mail_smtp_password",
        },
        "transport": "smtp",
        "ses": {
            "role_arn": "arn:aws:iam::111122223333:role/LockedSenderRole",
            "region": "eu-west-3",
            "sender_address": "ses-locked@example.com",
            "sender_name": "Provider SES Locked",
            "configuration_set": "locked-configuration-set",
            "instance_id": "lockedinstance01",
            "external_id": "secret://mail_ses_external_id",
        },
    },
    "embedded_tools": {
        "web": {
            "enabled": True,
            "search_engine": "searxng",
            "searxng_url": "https://search.locked.example.net",
        },
        "documents": {"mode": "read_write"},
        "archives": {"enabled": True},
    },
    "conversation": {"max_tool_iterations": 17},
    "voice": {"elevenlabs": {"model_id": "eleven_v3"}},
}
LOCKED_SECRETS = {
    "mail_smtp_password": "pw-locked-mail-dev-only",
    "mail_ses_external_id": "external-locked-dev-only",
    "embedded_tools_web_brave_api_key": "brave-locked-dev-only",
    "embedded_tools_web_google_api_key": "google-locked-dev-only",
    "embedded_tools_web_bing_api_key": "bing-locked-dev-only",
}
UNLOCKED_SECRET = "sk-elevenlabs-unlocked-dev-only"
LEAKS = [
    "smtp.locked.example.com",
    "spark-locked@example.com",
    "Provider Mail Locked",
    "provider-user-locked",
    "LockedSenderRole",
    "ses-locked@example.com",
    "Provider SES Locked",
    "locked-configuration-set",
    "lockedinstance01",
    "search.locked.example.net",
    *LOCKED_SECRETS.values(),
    UNLOCKED_SECRET,
]

ROLES = [ADMINISTRATOR, AUDITOR, POWER_USER, USER]

#: Every settings-area route and its answer for a locked key.
#: page: an administrator's page leaving locked fields out; refuses: a write refused 403
#: and audited; hides: a read leaving locked keys out; redirect: no settings of its own;
#: preferences: user scope, where an instance key is refused 400; personal: personal
#: mode only, refused on a server; mail-test: sends with the accessor's values and
#: reads no settings from the request; mcp: mcp.servers, which cannot be locked.
ROUTES: dict[tuple[str, str], str] = {
    ("GET", "/settings"): "redirect",
    ("GET", "/settings/preferences"): "redirect",
    **{("GET", path): "page" for path in ADMIN_PAGES},
    ("GET", PREFERENCES_PATH): "preferences",
    ("POST", "/settings/api/preferences"): "preferences",
    ("POST", "/settings/api/instance"): "refuses",
    ("POST", "/settings/api/secrets/clear"): "refuses",
    ("GET", "/settings/api/secrets"): "hides",
    ("POST", "/settings/api/mail/test"): "mail-test",
    ("PUT", "/api/connections/{connection_id}/plan/alerts"): "alerts",
    ("POST", "/settings/api/save"): "personal",
    ("POST", "/settings/api/lock"): "personal",
    ("POST", "/settings/api/unlock"): "personal",
    ("GET", "/settings/api/lock-status"): "personal",
    ("POST", "/settings/api/test-email"): "personal",
    ("GET", "/settings/api/browse-directory"): "personal",
    ("GET", "/settings/mcp/api/list"): "mcp",
    ("GET", "/settings/mcp/api/roles"): "mcp",
    ("POST", "/settings/mcp/api/save"): "mcp",
    ("POST", "/settings/mcp/api/test"): "mcp",
    ("POST", "/settings/mcp/api/toggle"): "mcp",
    ("POST", "/settings/mcp/api/token-key/rotate"): "mcp",
    ("DELETE", "/settings/mcp/api/{server_name}"): "mcp",
    ("GET", "/settings/mcp/api/{server_name}/config"): "mcp",
    ("POST", "/settings/mcp/api/{server_name}/oauth/sign-in"): "mcp",
    ("POST", "/settings/mcp/api/{server_name}/oauth/sign-out"): "mcp",
    ("GET", "/settings/mcp/api/{server_name}/tools"): "mcp",
    ("POST", "/settings/mcp/api/{server_name}/tools/refresh"): "mcp",
    ("GET", "/settings/mcp/api/{server_name}/users"): "mcp",
    ("POST", "/settings/mcp/api/{server_name}/users/{user_guid}/revoke"): "mcp",
}

#: What in an endpoint's source reads or writes instance settings or secret status.
_SETTINGS_CALLS = (
    "server_settings(",
    "_writer(",
    "_secret_status(",
    "SecretsWriter",
    "save_instance",
    "delete_instance",
)


def _settings_routes() -> set[tuple[str, str]]:
    """Every endpoint route in the settings area, or reading or writing settings anywhere."""
    found: set[tuple[str, str]] = set()
    package = spark.web.endpoints
    for info in pkgutil.iter_modules(package.__path__):
        module = importlib.import_module(f"{package.__name__}.{info.name}")
        for value in vars(module).values():
            if not isinstance(value, APIRouter):
                continue
            for route in value.routes:
                if not isinstance(route, APIRoute):
                    continue
                source = inspect.getsource(route.endpoint)
                area = (
                    route.path.startswith("/settings")
                    or route.path in ADMIN_PAGES
                    or route.path == PREFERENCES_PATH
                )
                if area or any(call in source for call in _SETTINGS_CALLS):
                    found |= {(method, route.path) for method in route.methods}
    return found


def _concrete(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "locked-test", path)


def _locked_keys_now() -> list[str]:
    return sorted(locks.locked_keys())


def _payload(key: str) -> Any:
    if registry.spec(key).secret:
        return "replacement-secret-dev-only"
    return registry.spec(key).default


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    yield
    locks.reset()
    mode.reset()
    accessor.reset()
    access.reset()
    audit.set_audit_hook(None)


@pytest.fixture
def config_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(DEPLOYMENT), encoding="utf-8", newline="\n")
    import spark.core.application as app_mod

    monkeypatch.setattr(app_mod, "_get_config_path", lambda: path)
    return path


@pytest.fixture
def store() -> MemorySecrets:
    return MemorySecrets({**LOCKED_SECRETS, "voice_elevenlabs_api_key": UNLOCKED_SECRET})


@pytest.fixture
def audited(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The audit events endpoints emit (warden's recorder is not installed in these tests)."""
    from spark.identity import audit as identity_audit

    events: list[dict[str, Any]] = []

    async def emit_request(
        request: Any, action: str, outcome: str = "success", **fields: Any
    ) -> int:
        events.append({"action": action, "outcome": outcome, **fields})
        return len(events)

    monkeypatch.setattr(identity_audit, "emit_request", emit_request)
    return events


@pytest.fixture
def signed_in_as() -> Holder:
    return Holder(identity_for(ADMINISTRATOR, user_guid="admin-guid"))


@pytest.fixture
def server(
    config_file: Path, store: MemorySecrets, pg_url: str, signed_in_as: Holder
) -> Iterator[TestClient]:
    db = DatabaseSettings(Dialect.POSTGRESQL, url=pg_url)
    mode.configure(RuntimeSettings(Mode.SERVER, db))
    locks.configure(locks.expand(LOCK)[0])
    app = create_app(Ctx(config_file, store))  # type: ignore[arg-type]
    app.add_middleware(AsIdentity, holder=signed_in_as)
    attach_database(app, db, True)
    options = {"loop_factory": asyncio.SelectorEventLoop} if sys.platform == "win32" else {}
    with TestClient(app, backend_options=options) as client:
        sign_in(client)
        yield client


def _rows(client: TestClient) -> list[str]:
    sync_db = client.app.state.sync_db  # type: ignore[attr-defined]
    return [str(r["key"]) for r in sync_db.fetch_all("SELECT key FROM instance_settings")]


def _no_leak(text: str) -> None:
    for value in LEAKS:
        assert value not in text, value


def _no_locked_control(text: str) -> None:
    for key in _locked_keys_now():
        assert f'data-key="{key}"' not in text, key


class TestTheLockUsedHere:
    def test_the_lock_expands_as_intended(self) -> None:
        keys, problems = locks.expand(LOCK)
        assert problems == []
        assert "mail.smtp.password" in keys
        assert {"mail.transport", "mail.ses.role_arn", "mail.ses.external_id"} <= keys
        assert "embedded_tools.web.brave_api_key" in keys
        assert "voice.elevenlabs.api_key" not in keys


@pytest.mark.postgres
class TestPages:
    def test_no_page_shows_a_locked_control_or_value(self, server: TestClient) -> None:
        for path in ADMIN_PAGES:
            resp = server.get(path)
            assert resp.status_code == 200, path
            _no_locked_control(resp.text)
            _no_leak(resp.text)

    def test_a_wholly_locked_section_shows_only_the_notice(self, server: TestClient) -> None:
        text = server.get("/admin/mail").text
        assert MANAGED in text
        assert 'data-key="mail.' not in text

    def test_the_mail_test_stays_when_mail_is_wholly_locked(self, server: TestClient) -> None:
        # Question 132 (e): a client's administrator checks the provider's mail works.
        assert 'id="btn-mail-test"' in server.get("/admin/mail").text

    @pytest.mark.parametrize(
        "change",
        [
            {"mail.transport": "ses_role"},
            {"mail.ses.region": "Sydney"},
            {"mail.ses.external_id": "x"},
        ],
        ids=str,
    )
    def test_the_lock_refuses_before_the_mail_check(
        self, server: TestClient, audited: list[dict[str, Any]], change: dict[str, str]
    ) -> None:
        resp = server.post("/settings/api/instance", json=change)
        assert resp.status_code == 403
        assert resp.json()["keys"] == list(change)
        assert [e["resource_id"] for e in audited] == list(change)
        assert _rows(server) == []

    def test_a_wholly_locked_tool_category_has_no_control(self, server: TestClient) -> None:
        text = server.get("/admin/tools").text
        assert MANAGED in text
        assert 'data-tool-category="web"' not in text
        assert 'data-key="embedded_tools.web.' not in text

    def test_a_partly_locked_category_keeps_its_other_controls(self, server: TestClient) -> None:
        text = server.get("/admin/tools").text
        assert 'data-key="embedded_tools.documents.enabled"' in text
        assert 'data-key="embedded_tools.documents.max_file_size_mb"' in text
        assert 'data-key="embedded_tools.documents.mode"' not in text

    def test_a_locked_switch_hides_only_the_switch(self, server: TestClient) -> None:
        text = server.get("/admin/tools").text
        assert 'data-tool-category="archives"' not in text
        assert 'data-key="embedded_tools.archives.enabled"' not in text
        assert 'data-key="embedded_tools.archives.mode"' in text

    def test_a_partly_locked_group_keeps_its_other_fields(self, server: TestClient) -> None:
        text = server.get("/admin/settings").text
        assert MANAGED in text
        assert 'data-key="conversation.max_tool_result_tokens"' in text
        assert 'data-key="voice.engine"' in text
        assert 'data-key="voice.elevenlabs.api_key"' in text
        assert 'data-key="conversation.max_tool_iterations"' not in text
        assert 'data-key="voice.elevenlabs.model_id"' not in text

    def test_an_unlocked_page_has_no_notice(self, server: TestClient) -> None:
        assert MANAGED not in server.get("/admin/security").text

    def test_the_page_builders_never_receive_a_locked_value(self) -> None:
        from spark.web.endpoints.settings import _source_value

        locks.configure(["mail.smtp.host"])

        class Source:
            def get(self, key: str) -> Any:
                return "smtp.locked.example.com"

        value = _source_value(Source())
        assert value("mail.smtp.host", "fallback") == "fallback"
        assert value("mail.smtp.port", "fallback") == "smtp.locked.example.com"


@pytest.mark.postgres
class TestReads:
    def test_secret_status_leaves_locked_secrets_out(self, server: TestClient) -> None:
        resp = server.get("/settings/api/secrets")
        assert resp.status_code == 200
        status = resp.json()
        assert status["voice.elevenlabs.api_key"] is True
        for key in _locked_keys_now():
            assert key not in status, key
        _no_leak(resp.text)

    def test_the_accessor_still_reads_the_deployment_values(self, server: TestClient) -> None:
        assert accessor.get("mail.smtp.host") == "smtp.locked.example.com"
        assert accessor.get("conversation.max_tool_iterations") == 17
        assert accessor.get("embedded_tools.documents.mode") == "read_write"


@pytest.mark.postgres
class TestWrites:
    @pytest.mark.parametrize("key", sorted(locks.expand(LOCK)[0]))
    def test_every_locked_key_is_refused_audited_and_not_written(
        self,
        server: TestClient,
        store: MemorySecrets,
        audited: list[dict[str, Any]],
        key: str,
    ) -> None:
        before = dict(store.data)
        resp = server.post("/settings/api/instance", json={key: _payload(key)})
        assert resp.status_code == 403
        assert resp.json() == {"detail": "managed by your provider", "keys": [key]}
        assert _rows(server) == []
        assert store.data == before
        secret = registry.spec(key).secret
        assert audited == [
            {
                "action": (
                    "spark.settings.secret.changed" if secret else "spark.settings.instance.changed"
                ),
                "outcome": "failure",
                "resource_type": "setting",
                "resource_id": key,
                "details": {"scope": "instance", "change": "set", "reason": "locked"},
            }
        ]

    @pytest.mark.parametrize("value", [None, ""])
    def test_an_empty_value_for_a_locked_key_is_refused(
        self, server: TestClient, value: Any
    ) -> None:
        resp = server.post("/settings/api/instance", json={"mail.smtp.password": value})
        assert resp.status_code == 403

    def test_a_mixed_request_is_refused_whole(
        self, server: TestClient, audited: list[dict[str, Any]]
    ) -> None:
        resp = server.post(
            "/settings/api/instance",
            json={
                "voice.engine": "elevenlabs",
                "mail.smtp.host": "smtp.admin.example.org",
            },
        )
        assert resp.status_code == 403
        assert resp.json()["keys"] == ["mail.smtp.host"]
        assert _rows(server) == []
        assert [e["resource_id"] for e in audited] == ["mail.smtp.host"]

    def test_unlocked_keys_still_save(self, server: TestClient) -> None:
        resp = server.post(
            "/settings/api/instance",
            json={
                "voice.engine": "elevenlabs",
                "conversation.max_tool_result_tokens": 900,
            },
        )
        assert resp.status_code == 200
        assert accessor.get("voice.engine") == "elevenlabs"
        assert sorted(_rows(server)) == [
            "conversation.max_tool_result_tokens",
            "voice.engine",
        ]

    def test_clearing_a_locked_secret_is_refused_and_audited(
        self, server: TestClient, store: MemorySecrets, audited: list[dict[str, Any]]
    ) -> None:
        resp = server.post("/settings/api/secrets/clear", json={"key": "mail.smtp.password"})
        assert resp.status_code == 403
        assert resp.json() == {
            "detail": "managed by your provider",
            "keys": ["mail.smtp.password"],
        }
        assert store.data["mail_smtp_password"] == LOCKED_SECRETS["mail_smtp_password"]
        assert audited == [
            {
                "action": "spark.settings.secret.changed",
                "outcome": "failure",
                "resource_type": "setting",
                "resource_id": "mail.smtp.password",
                "details": {"scope": "instance", "change": "clear", "reason": "locked"},
            }
        ]

    def test_clearing_an_unlocked_secret_still_works(
        self, server: TestClient, store: MemorySecrets
    ) -> None:
        resp = server.post("/settings/api/secrets/clear", json={"key": "voice.elevenlabs.api_key"})
        assert resp.status_code == 200
        assert "voice_elevenlabs_api_key" not in store.data

    @pytest.mark.parametrize("role", ROLES)
    def test_every_role_is_refused_and_audited(
        self,
        server: TestClient,
        signed_in_as: Holder,
        store: MemorySecrets,
        audited: list[dict[str, Any]],
        role: str,
    ) -> None:
        signed_in_as.identity = identity_for(role, user_guid=f"{role}-guid")
        before = dict(store.data)
        saved = server.post("/settings/api/instance", json={"mail.smtp.host": "x.example.org"})
        cleared = server.post("/settings/api/secrets/clear", json={"key": "mail.smtp.password"})
        assert saved.status_code == 403
        assert cleared.status_code == 403
        assert saved.json()["detail"] == "managed by your provider"
        assert cleared.json()["detail"] == "managed by your provider"
        assert _rows(server) == []
        assert store.data == before
        assert [(e["resource_id"], e["outcome"]) for e in audited] == [
            ("mail.smtp.host", "failure"),
            ("mail.smtp.password", "failure"),
        ]


@pytest.mark.postgres
class TestEveryRoute:
    def test_every_settings_route_is_listed(self) -> None:
        found = _settings_routes()
        assert sorted(found - set(ROUTES)) == [], "add the route to ROUTES with its guard"
        assert sorted(set(ROUTES) - found) == [], "a listed route no longer exists"

    @pytest.mark.parametrize(
        "route", sorted(r for r, _kind in ROUTES.items() if r[0] == "GET"), ids=str
    )
    def test_no_read_shows_a_locked_value(self, server: TestClient, route: Any) -> None:
        resp = server.get(_concrete(route[1]), follow_redirects=False)
        _no_leak(resp.text)
        _no_locked_control(resp.text)
        if resp.headers.get("content-type", "").startswith("application/json"):
            for key in _locked_keys_now():
                assert key not in resp.text, (route, key)

    @pytest.mark.parametrize(
        "route",
        sorted(r for r, kind in ROUTES.items() if r[0] != "GET" and kind != "mail-test"),
        ids=str,
    )
    def test_no_write_changes_a_locked_key(
        self, server: TestClient, store: MemorySecrets, route: Any
    ) -> None:
        method, path = route
        kind = ROUTES[route]
        before = {k: v for k, v in store.data.items() if k in LOCKED_SECRETS}
        for key in _locked_keys_now():
            resp = server.request(method, _concrete(path), json={key: _payload(key), "key": key})
            if kind == "refuses":
                assert resp.status_code == 403, (route, key)
            elif kind == "preferences":
                assert resp.status_code == 400, (route, key)
            else:
                assert resp.status_code >= 400, (route, key)
            _no_leak(resp.text)
        assert [k for k in _rows(server) if locks.is_locked(k)] == []
        assert {k: v for k, v in store.data.items() if k in LOCKED_SECRETS} == before

    def test_the_mail_test_reads_nothing_from_the_request(self) -> None:
        from spark.web.endpoints.settings import send_test_mail

        source = inspect.getsource(send_test_mail)
        assert "request.json" not in source
        assert "_writer(" not in source and ".set(" not in source


# -- Personal mode ----------------------------------------------------------------------


@pytest.fixture
def personal(config_file: Path, store: MemorySecrets, sqlite_settings: Any) -> Iterator[Any]:
    mode.configure(RuntimeSettings(Mode.PERSONAL, sqlite_settings))
    app = create_app(Ctx(config_file, store))  # type: ignore[arg-type]
    with app_client(app, sqlite_settings) as client:
        sign_in(client)
        yield client


class TestPersonalMode:
    def test_the_one_page_is_unchanged(self, personal: TestClient) -> None:
        text = personal.get("/settings").text
        assert MANAGED not in text
        assert 'data-key="embedded_tools.web.enabled"' in text
        assert 'data-key="conversation.max_tool_iterations"' in text

    def test_saving_is_unchanged(self, personal: TestClient, config_file: Path) -> None:
        resp = personal.post("/settings/api/save", json={"conversation.max_tool_iterations": 9})
        assert resp.status_code == 200
        saved = yaml.safe_load(config_file.read_text(encoding="utf-8"))
        assert saved["conversation"]["max_tool_iterations"] == 9
