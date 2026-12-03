"""The deployment lock (MP13): instance settings the deployment owns.

A hosted deployment lists the instance settings it owns in its start-up
configuration, ``deployment.locked_keys`` (``config.yaml``, the AWS settings
document, or ``SPARK__DEPLOYMENT__LOCKED_KEYS`` comma-separated). Each entry is an
exact instance setting key (``mail.smtp.host``) or a group prefix ending in ``.*``
(``mail.smtp.*``, every instance setting under ``mail.smtp.``). Entries are matched
against the registry, so a setting added later is lockable with no further code.

For a locked key SPARK takes the value from the deployment: a plain setting from
the start-up configuration at the key's own dotted path, a secret from konfig's
secrets store under its usual name. No page or API shows it or changes it, for any
role, administrators included; SPARK's own code reads it through the accessor as
any other setting.

:func:`spark.instance_settings.startup.validate` checks the list and installs it
with :func:`configure`; server mode only. Other code asks :func:`is_locked` and
:func:`locked_keys`. Every writer of instance settings and secrets calls
:func:`check`, so no route can write a locked key even if it forgets to ask.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Final

from spark.instance_settings import registry
from spark.instance_settings.registry import Scope, SettingsError

__all__ = [
    "LOCKED_KEYS_SETTING",
    "REASON",
    "LockedSettingError",
    "check",
    "configure",
    "entries",
    "expand",
    "is_locked",
    "locked_keys",
    "reset",
]

#: The start-up key listing the locked keys.
LOCKED_KEYS_SETTING: Final = "deployment.locked_keys"

#: The fixed reason every refusal gives.
REASON: Final = "managed by your provider"

_GROUP_SUFFIX = ".*"


class LockedSettingError(SettingsError):
    """The setting is the deployment's; nothing in SPARK may change it."""

    def __init__(self, key: str) -> None:
        super().__init__(f"{key} is {REASON}")
        self.key = key


_locked: frozenset[str] = frozenset()


def configure(keys: Iterable[str]) -> None:
    """Install the locked keys (exact keys, already expanded) for this process."""
    global _locked
    _locked = frozenset(keys)


def reset() -> None:
    """Lock nothing (tests, and personal mode)."""
    configure(())


def locked_keys() -> frozenset[str]:
    """Every locked key, exact; empty when nothing is locked (always in personal mode)."""
    return _locked


def is_locked(key: str) -> bool:
    """Whether the deployment owns ``key``."""
    return key in _locked


def check(key: str) -> None:
    """Raise :class:`LockedSettingError` if ``key`` is locked."""
    if key in _locked:
        raise LockedSettingError(key)


def entries(raw: Any) -> list[str] | None:
    """The entries of a ``deployment.locked_keys`` value: a list, or comma-separated text.

    ``None`` when the value has another shape.
    """
    if raw is None:
        return []
    if isinstance(raw, str):
        return [part for part in raw.split(",")]
    if isinstance(raw, (list, tuple)) and all(isinstance(item, str) for item in raw):
        return list(raw)
    return None


def _lockable(key: str) -> bool:
    spec = registry.spec(key)
    return spec.scope is Scope.INSTANCE and key not in registry.NOT_LOCKABLE


def _well_formed(entry: str) -> bool:
    body = entry.removesuffix(_GROUP_SUFFIX)
    parts = body.split(".")
    return bool(body) and "*" not in body and all(parts)


def expand(raw_entries: Iterable[str]) -> tuple[frozenset[str], list[str]]:
    """The exact keys ``raw_entries`` lock, and every problem with them (keys named, no values)."""
    keys: set[str] = set()
    problems: list[str] = []
    instance = registry.keys(Scope.INSTANCE)
    for raw in raw_entries:
        entry = raw.strip()
        if not _well_formed(entry):
            problems.append(
                f"{entry!r} is not a setting key or a group prefix ending in {_GROUP_SUFFIX}"
            )
            continue
        if entry.endswith(_GROUP_SUFFIX):
            prefix = entry[:-1]
            matched = [k for k in instance if k.startswith(prefix)]
            if not matched:
                problems.append(f"{entry} matches no instance setting")
                continue
            refused = sorted(k for k in matched if not _lockable(k))
            if refused:
                problems.append(
                    f"{entry} matches settings that cannot be locked: {', '.join(refused)}"
                )
                continue
            keys.update(matched)
            continue
        if not registry.is_known(entry):
            if registry.is_internal(entry) or registry.is_retired(entry):
                problems.append(f"{entry} cannot be locked")
            else:
                problems.append(f"{entry} is not a setting")
            continue
        if not _lockable(entry):
            problems.append(f"{entry} cannot be locked")
            continue
        keys.add(entry)
    return frozenset(keys), problems
