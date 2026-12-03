"""The deployment lock (MP13): keys the deployment owns, listed in start-up configuration.

Guards under test: the list is matched against the registry (exact keys and
``.*`` group prefixes); start-up refuses an unknown, unlockable or malformed
entry, a locked key with no deployment value and any lock in personal mode, naming
keys and never values; the helpers other code asks (:func:`is_locked`,
:func:`locked_keys`) answer from the configured lock.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from spark import instance_settings
from spark.instance_settings import locks, registry, startup
from spark.instance_settings.locks import LockedSettingError
from spark.instance_settings.registry import Scope, SettingsError
from spark.instance_settings.startup import StartupConfigError
from tests.test_instance_settings_startup import SQLITE, Konfig, Store, _server

DB_URL = "postgresql://spark:pw-locks-dev-only@db.example.com:5432/spark"
PASSWORD = "pw-locked-mail-dev-only"
HOST = "smtp.locked.example.com"

MAIL_VALUES: dict[str, Any] = {
    "mail.smtp.host": HOST,
    "mail.smtp.port": 2525,
    "mail.smtp.tls": "implicit",
    "mail.smtp.sender_address": "spark@example.com",
    "mail.smtp.sender_name": "Provider Mail",
    "mail.smtp.username": "provider-user",
}
MAIL_PLAIN = sorted(MAIL_VALUES)
MAIL_ALL = sorted([*MAIL_VALUES, "mail.smtp.password"])


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    locks.reset()
    yield
    locks.reset()


def _store(**extra: str) -> Store:
    return Store({"database_url": DB_URL, "mail_smtp_password": PASSWORD, **extra})


def _validate(values: dict[str, Any], store: Store | None = None) -> Any:
    return startup.validate(
        Konfig(values),
        store if store is not None else _store(),
        default_sqlite_path=SQLITE,
        environ={"KONFIG_MASTER_KEY": "mk-dev-only"},
    )


def _locked(entries: Any, **values: Any) -> dict[str, Any]:
    return _server(**{"deployment.locked_keys": entries, **MAIL_VALUES, **values})


# -- The helpers ---------------------------------------------------------------------


class TestHelpers:
    def test_nothing_is_locked_until_configured(self) -> None:
        assert locks.locked_keys() == frozenset()
        assert locks.is_locked("mail.smtp.host") is False

    def test_configure_and_reset(self) -> None:
        locks.configure(["mail.smtp.host", "voice.engine"])
        assert locks.locked_keys() == frozenset({"mail.smtp.host", "voice.engine"})
        assert locks.is_locked("mail.smtp.host") is True
        assert locks.is_locked("mail.smtp.port") is False
        locks.reset()
        assert locks.locked_keys() == frozenset()

    def test_check_raises_for_a_locked_key_only(self) -> None:
        locks.configure(["voice.engine"])
        locks.check("voice.mode.nothing")  # not locked: no error, even if unknown
        with pytest.raises(LockedSettingError) as info:
            locks.check("voice.engine")
        assert info.value.key == "voice.engine"
        assert isinstance(info.value, SettingsError)
        assert "managed by your provider" in str(info.value)

    def test_reexported_from_the_package(self) -> None:
        assert instance_settings.is_locked is locks.is_locked
        assert instance_settings.locked_keys is locks.locked_keys

    def test_the_locked_keys_setting_is_start_up_configuration(self) -> None:
        spec = registry.spec(locks.LOCKED_KEYS_SETTING)
        assert locks.LOCKED_KEYS_SETTING == "deployment.locked_keys"
        assert spec.scope is Scope.STARTUP
        assert spec.default == []

    def test_unlockable_keys_are_registered_instance_settings(self) -> None:
        for key in registry.NOT_LOCKABLE:
            assert registry.spec(key).scope is Scope.INSTANCE


class TestExpand:
    def test_exact_keys(self) -> None:
        keys, problems = locks.expand(["mail.smtp.host", "voice.engine"])
        assert problems == []
        assert keys == frozenset({"mail.smtp.host", "voice.engine"})

    def test_a_group_prefix_matches_every_instance_key_under_it(self) -> None:
        keys, problems = locks.expand(["mail.smtp.*"])
        assert problems == []
        assert keys == frozenset(MAIL_ALL)

    def test_a_prefix_matches_whole_segments_only(self) -> None:
        keys, problems = locks.expand(["voice.elevenlabs.*"])
        assert problems == []
        assert "voice.engine" not in keys
        assert all(k.startswith("voice.elevenlabs.") for k in keys)
        # A user preference under the prefix is never locked.
        assert "voice.elevenlabs.default_voice_id" not in keys

    def test_entries_are_trimmed_and_repeats_collapse(self) -> None:
        keys, problems = locks.expand([" voice.engine ", "voice.engine"])
        assert problems == []
        assert keys == frozenset({"voice.engine"})

    def test_unknown_key(self) -> None:
        _keys, problems = locks.expand(["mail.smtp.hots"])
        assert problems == ["mail.smtp.hots is not a setting"]

    @pytest.mark.parametrize(
        "key",
        [
            "mode",  # start-up
            "database.url",  # start-up secret
            "deployment.locked_keys",  # the lock itself
            "interface.theme",  # a user preference
            "bootstrap.bedrock.seeded",  # internal bookkeeping
            "providers.anthropic.enabled",  # retired
            "mcp.servers",  # shown by other pages as a feature
            "skills.disabled_builtin",
            "buttons.tool_classes",
            "buttons.disabled_tools",
        ],
    )
    def test_keys_that_cannot_be_locked(self, key: str) -> None:
        _keys, problems = locks.expand([key])
        assert problems == [f"{key} cannot be locked"]

    def test_a_prefix_matching_nothing(self) -> None:
        _keys, problems = locks.expand(["mail.imap.*"])
        assert problems == ["mail.imap.* matches no instance setting"]

    def test_a_prefix_reaching_an_unlockable_key_is_refused(self) -> None:
        _keys, problems = locks.expand(["buttons.*"])
        assert problems == [
            "buttons.* matches settings that cannot be locked: "
            "buttons.disabled_tools, buttons.tool_classes"
        ]

    @pytest.mark.parametrize("entry", ["", "  ", "*", ".*", "mail*", "mail.*.host", "mail.smtp.**"])
    def test_malformed_entries(self, entry: str) -> None:
        _keys, problems = locks.expand([entry])
        assert len(problems) == 1
        assert "is not a setting key or a group prefix ending in .*" in problems[0]

    def test_every_problem_is_listed(self) -> None:
        _keys, problems = locks.expand(["nope.nope", "mode", "nope.*"])
        assert len(problems) == 3


# -- Start-up validation --------------------------------------------------------------


class TestStartup:
    def test_no_list_locks_nothing(self) -> None:
        config = _validate(_server())
        assert config.locked_keys == frozenset()
        assert locks.locked_keys() == frozenset()

    def test_an_empty_list_locks_nothing(self) -> None:
        assert _validate(_server(**{"deployment.locked_keys": []})).locked_keys == frozenset()

    def test_a_list_from_the_settings_document(self) -> None:
        config = _validate(_locked(["mail.smtp.*"]))
        assert config.locked_keys == frozenset(MAIL_ALL)

    def test_validation_installs_the_lock(self) -> None:
        _validate(_locked(["mail.smtp.host"]))
        assert locks.locked_keys() == frozenset({"mail.smtp.host"})
        assert locks.is_locked("mail.smtp.host")

    def test_a_comma_separated_environment_value(self) -> None:
        # SPARK__DEPLOYMENT__LOCKED_KEYS=mail.smtp.host,mail.smtp.port
        config = _validate(_locked("mail.smtp.host, mail.smtp.port"))
        assert config.locked_keys == frozenset({"mail.smtp.host", "mail.smtp.port"})

    def test_a_value_of_the_wrong_shape(self) -> None:
        with pytest.raises(StartupConfigError, match="deployment.locked_keys"):
            _validate(_locked({"mail": "smtp"}))

    def test_an_unknown_key_stops_start_up(self) -> None:
        with pytest.raises(StartupConfigError, match="mail.smtp.hots is not a setting"):
            _validate(_locked(["mail.smtp.hots"]))

    def test_a_prefix_matching_nothing_stops_start_up(self) -> None:
        with pytest.raises(StartupConfigError, match=r"mail\.imap\.\* matches no instance setting"):
            _validate(_locked(["mail.imap.*"]))

    def test_an_unlockable_key_stops_start_up(self) -> None:
        with pytest.raises(StartupConfigError, match="mcp.servers cannot be locked"):
            _validate(_locked(["mcp.servers"]))

    def test_a_locked_key_with_no_value_stops_start_up(self) -> None:
        values = _locked(["mail.smtp.*"])
        del values["mail.smtp.sender_name"]
        with pytest.raises(StartupConfigError, match="mail.smtp.sender_name has no value"):
            _validate(values)

    def test_an_invalid_locked_value_stops_start_up_without_the_value(self) -> None:
        with pytest.raises(StartupConfigError) as info:
            _validate(_locked(["mail.smtp.tls"], **{"mail.smtp.tls": "carrier-pigeon"}))
        message = str(info.value)
        assert "mail.smtp.tls" in message
        assert "carrier-pigeon" not in message

    def test_a_locked_value_is_strict_not_defaulted(self) -> None:
        # The accessor would fall back to the default; a locked key must not.
        with pytest.raises(StartupConfigError, match="mail.smtp.port"):
            _validate(_locked(["mail.smtp.port"], **{"mail.smtp.port": 99999}))

    def test_a_locked_secret_missing_from_the_store_stops_start_up(self) -> None:
        store = Store({"database_url": DB_URL})
        with pytest.raises(StartupConfigError, match="mail.smtp.password has no value"):
            _validate(_locked(["mail.smtp.password"]), store)

    def test_a_locked_secret_in_the_store(self) -> None:
        config = _validate(_locked(["mail.smtp.password"]))
        assert config.locked_keys == frozenset({"mail.smtp.password"})

    def test_every_problem_in_one_refusal_and_no_value_in_it(self) -> None:
        values = _locked(["nope.nope", "mode", "mail.smtp.*"])
        del values["mail.smtp.host"]
        store = Store({"database_url": DB_URL})
        with pytest.raises(StartupConfigError) as info:
            _validate(values, store)
        message = str(info.value)
        for part in (
            "nope.nope is not a setting",
            "mode cannot be locked",
            "mail.smtp.host has no value",
            "mail.smtp.password has no value",
        ):
            assert part in message
        for value in (PASSWORD, "provider-user", "spark@example.com", DB_URL):
            assert value not in message

    def test_a_refusal_leaves_nothing_locked(self) -> None:
        locks.configure(["voice.engine"])
        with pytest.raises(StartupConfigError):
            _validate(_locked(["nope.nope"]))
        assert locks.locked_keys() == frozenset()

    def test_personal_mode_refuses_a_lock(self) -> None:
        with pytest.raises(StartupConfigError, match="server mode only"):
            _validate({"deployment.locked_keys": ["mail.smtp.host"], **MAIL_VALUES}, Store())

    def test_personal_mode_without_a_lock_is_unchanged(self) -> None:
        locks.configure(["voice.engine"])
        config = _validate({"deployment.locked_keys": []}, Store())
        assert config.locked_keys == frozenset()
        assert locks.locked_keys() == frozenset()


class TestBundles:
    def test_an_export_never_carries_a_lockable_key(self) -> None:
        """Bundles carry user preferences only; every key a deployment may lock is left out."""
        from spark.bundles.exporter import user_preferences

        lockable = [k for k in registry.keys(Scope.INSTANCE) if k not in registry.NOT_LOCKABLE]
        assert lockable
        assert user_preferences(dict.fromkeys(lockable, "x")) == {}
