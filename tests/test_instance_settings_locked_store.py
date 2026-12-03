"""Locked keys below the web layer, on SQLite and PostgreSQL (MP13).

Guards under test: the accessor answers a locked key from the deployment's start-up
configuration whatever the database holds; a stored row of a locked key is ignored
and reported once; every writer (the repository, :class:`ServerSettings` and the
secrets writer) refuses a locked key, so no route can write one; server-side
consumers still read locked values.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import Any

import pytest

from spark.instance_settings import accessor, audit, consumers, locks, repository
from spark.instance_settings.accessor import ServerSettings
from spark.instance_settings.audit import SettingChange
from spark.instance_settings.locks import LockedSettingError
from spark.instance_settings.secrets import SecretsWriter

HOST = "smtp.locked.example.com"
PASSWORD = "pw-locked-store-dev-only"
STARTUP = {
    "mail.smtp.host": HOST,
    "mail.smtp.port": "2525",
    "embedded_tools.web.search_engine": "searxng",
    "embedded_tools.web.searxng_url": "https://search.example.net",
}


class FakeKonfig:
    def __init__(self, values: dict[str, Any]) -> None:
        self.values = values

    def get(self, key: str, default: Any = None) -> Any:
        return self.values.get(key, default)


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


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    locks.reset()
    yield
    locks.reset()
    accessor.reset()
    audit.set_audit_hook(None)


async def _row(db: Any, key: str, value: str) -> None:
    await db.execute(
        "INSERT INTO instance_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, ?)",
        (key, value, "2026-12-03T00:00:00+00:00", "admin-before-the-lock"),
    )


def _repository_untouched(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the repository fail the test if reached: the accessor must refuse first."""

    async def reached(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the repository was reached for a locked key")

    monkeypatch.setattr(repository, "save_instance", reached)
    monkeypatch.setattr(repository, "delete_instance", reached)


async def _keys(db: Any) -> list[str]:
    return sorted(str(r["key"]) for r in await db.fetch_all("SELECT key FROM instance_settings"))


class TestAccessor:
    async def test_a_locked_key_reads_the_deployment_value(self, spark_db: Any) -> None:
        locks.configure(["mail.smtp.host", "mail.smtp.port"])
        source = ServerSettings(spark_db, FakeKonfig(STARTUP))
        await source.reload()
        assert source.get("mail.smtp.host") == HOST
        assert source.get("mail.smtp.port") == 2525

    async def test_a_stored_row_of_a_locked_key_is_ignored(self, spark_db: Any) -> None:
        await _row(spark_db, "mail.smtp.host", '"smtp.admin.example.org"')
        locks.configure(["mail.smtp.host"])
        source = ServerSettings(spark_db, FakeKonfig(STARTUP))
        await source.reload()
        assert source.get("mail.smtp.host") == HOST

    async def test_the_process_accessor_answers_the_same(self, spark_db: Any) -> None:
        await _row(spark_db, "mail.smtp.host", '"smtp.admin.example.org"')
        locks.configure(["mail.smtp.host"])
        source = ServerSettings(spark_db, FakeKonfig(STARTUP))
        await source.reload()
        accessor.configure(source)
        assert accessor.get("mail.smtp.host") == HOST

    async def test_unlocked_keys_still_come_from_the_database(self, spark_db: Any) -> None:
        await repository.save_instance(spark_db, "voice.engine", "elevenlabs", actor="a")
        locks.configure(["mail.smtp.host"])
        source = ServerSettings(spark_db, FakeKonfig({**STARTUP, "voice.engine": "browser"}))
        await source.reload()
        assert source.get("voice.engine") == "elevenlabs"
        assert source.get("mail.smtp.port") == 587  # not locked: default, not konfig's

    async def test_a_stored_locked_row_is_reported_once_by_name(
        self, spark_db: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        await _row(spark_db, "mail.smtp.host", '"smtp.admin.example.org"')
        locks.configure(["mail.smtp.host"])
        source = ServerSettings(spark_db, FakeKonfig(STARTUP))
        with caplog.at_level(logging.WARNING, logger="spark.instance_settings.accessor"):
            await source.reload()
            await source.reload()
        reports = [r.getMessage() for r in caplog.records if "managed by" in r.getMessage()]
        assert len(reports) == 1
        assert "mail.smtp.host" in reports[0]
        assert "smtp.admin.example.org" not in reports[0]

    async def test_no_report_without_a_stored_locked_row(
        self, spark_db: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        locks.configure(["mail.smtp.host"])
        source = ServerSettings(spark_db, FakeKonfig(STARTUP))
        with caplog.at_level(logging.WARNING, logger="spark.instance_settings.accessor"):
            await source.reload()
        assert not [r for r in caplog.records if "managed by" in r.getMessage()]


class TestWritersRefuse:
    async def test_server_settings_set_refused_and_nothing_written(
        self, spark_db: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        locks.configure(["mail.smtp.host"])
        source = ServerSettings(spark_db, FakeKonfig(STARTUP))
        await source.reload()
        changes: list[SettingChange] = []
        audit.set_audit_hook(changes.append)
        _repository_untouched(monkeypatch)
        with pytest.raises(LockedSettingError):
            await source.set("mail.smtp.host", "smtp.admin.example.org", actor="admin")
        assert await _keys(spark_db) == []
        assert source.get("mail.smtp.host") == HOST
        assert changes == []

    async def test_server_settings_clear_refused(
        self, spark_db: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        await _row(spark_db, "mail.smtp.host", '"smtp.admin.example.org"')
        locks.configure(["mail.smtp.host"])
        source = ServerSettings(spark_db, FakeKonfig(STARTUP))
        await source.reload()
        _repository_untouched(monkeypatch)
        with pytest.raises(LockedSettingError):
            await source.clear("mail.smtp.host", actor="admin")
        assert await _keys(spark_db) == ["mail.smtp.host"]

    async def test_repository_save_refused(self, spark_db: Any) -> None:
        locks.configure(["mail.smtp.host"])
        with pytest.raises(LockedSettingError):
            await repository.save_instance(spark_db, "mail.smtp.host", "x.example.org", actor="a")
        assert await _keys(spark_db) == []

    async def test_repository_delete_refused(self, spark_db: Any) -> None:
        await _row(spark_db, "mail.smtp.host", '"smtp.admin.example.org"')
        locks.configure(["mail.smtp.host"])
        with pytest.raises(LockedSettingError):
            await repository.delete_instance(spark_db, "mail.smtp.host", actor="a")
        assert await _keys(spark_db) == ["mail.smtp.host"]

    async def test_unlocked_keys_are_still_written(self, spark_db: Any) -> None:
        locks.configure(["mail.smtp.host"])
        source = ServerSettings(spark_db, FakeKonfig(STARTUP))
        await source.reload()
        await source.set("mail.smtp.port", 2525, actor="admin")
        assert await _keys(spark_db) == ["mail.smtp.port"]

    def test_secrets_writer_set_refused(self) -> None:
        locks.configure(["mail.smtp.password"])
        store = MemorySecrets({"mail_smtp_password": PASSWORD})
        changes: list[SettingChange] = []
        audit.set_audit_hook(changes.append)
        writer = SecretsWriter(store, None, server=True)
        with pytest.raises(LockedSettingError):
            writer.set("mail.smtp.password", "pw-admin-dev-only", actor="admin")
        assert store.data == {"mail_smtp_password": PASSWORD}
        assert changes == []

    def test_secrets_writer_clear_refused(self) -> None:
        locks.configure(["mail.smtp.password"])
        store = MemorySecrets({"mail_smtp_password": PASSWORD})
        with pytest.raises(LockedSettingError):
            SecretsWriter(store, None, server=True).clear("mail.smtp.password", actor="admin")
        assert store.data == {"mail_smtp_password": PASSWORD}

    def test_a_locked_secret_still_resolves_for_server_side_use(self) -> None:
        locks.configure(["mail.smtp.password"])
        store = MemorySecrets({"mail_smtp_password": PASSWORD})
        assert SecretsWriter(store, None, server=True).resolve("mail.smtp.password") == PASSWORD


class TestConsumers:
    async def test_instance_view_and_tools_config_read_deployment_values(
        self, spark_db: Any
    ) -> None:
        await _row(spark_db, "embedded_tools.web.search_engine", '"bing"')
        locks.configure(["embedded_tools.web.search_engine", "embedded_tools.web.searxng_url"])
        source = ServerSettings(spark_db, FakeKonfig(STARTUP))
        await source.reload()
        writer = SecretsWriter(MemorySecrets(), None, server=True)
        view = consumers.InstanceView(source, writer)
        assert view.get("embedded_tools.web.search_engine") == "searxng"
        config = consumers.embedded_tools_config(source, writer)
        assert config["embedded_tools"]["web"]["search_engine"] == "searxng"
        assert config["embedded_tools"]["web"]["searxng_url"] == "https://search.example.net"
