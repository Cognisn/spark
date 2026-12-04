"""The typed registry of every setting SPARK accepts: key, scope, default and validation.

Each key has a :class:`Scope`:

* ``INSTANCE``: administrator controlled. Postgres (``instance_settings``) in server
  mode, ``config.yaml`` in personal mode.
* ``USER``: a per-user preference (A4). ``user_preferences`` in server mode,
  ``config.yaml`` in personal mode.
* ``STARTUP``: read once from konfig at start-up (database URL, public base URL,
  logging). Never stored in the database. warden's own settings, the ``warden``
  section of konfig, are validated by warden itself at start-up.

A key flagged ``secret`` is only ever held by konfig's secrets store, under
:func:`secret_name` (the dotted key with its group, ``database.url`` becomes
``database_url``). Validation errors name the key and never echo the value.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Final
from urllib.parse import urlsplit

__all__ = [
    "BOOTSTRAP_BEDROCK_MARKER",
    "INTERNAL_KEYS",
    "NOT_LOCKABLE",
    "RETIRED_PREFIXES",
    "InvalidSettingError",
    "Kind",
    "Scope",
    "SettingSpec",
    "SettingsError",
    "UnknownSettingError",
    "coerce",
    "is_internal",
    "is_known",
    "is_offered",
    "is_retired",
    "keys",
    "offered_keys",
    "legacy_secret_name",
    "secret_keys",
    "secret_name",
    "spec",
]


class SettingsError(ValueError):
    """A setting was refused."""


class UnknownSettingError(SettingsError):
    """The key is not in the registry."""

    def __init__(self, key: str) -> None:
        super().__init__(f"unknown setting {key!r}")
        self.key = key


class InvalidSettingError(SettingsError):
    """The value is not valid for the key (the message never contains the value)."""

    def __init__(self, key: str, reason: str) -> None:
        super().__init__(f"invalid value for {key}: {reason}")
        self.key = key


class Scope(StrEnum):
    INSTANCE = "instance"
    USER = "user"
    STARTUP = "startup"


class Kind(StrEnum):
    BOOL = "bool"
    INT = "int"
    FLOAT = "float"
    STR = "str"
    URL = "url"
    CHOICE = "choice"
    STR_LIST = "str_list"
    MCP_SERVERS = "mcp_servers"
    POLICY_ACTIONS = "policy_actions"
    TOOL_CLASSES = "tool_classes"


@dataclass(frozen=True)
class SettingSpec:
    key: str
    kind: Kind
    scope: Scope
    default: Any = None
    secret: bool = False
    choices: tuple[str, ...] = ()
    minimum: float | None = None
    maximum: float | None = None
    description: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


_TRUE = frozenset({"true", "1", "yes", "on"})
_FALSE = frozenset({"false", "0", "no", "off"})
_MCP_TRANSPORTS = ("stdio", "http", "sse")
_POLICY_ACTIONS = ("mark", "warn", "withhold")
_TOOL_CLASSES = ("read", "write", "destructive")


def _bool(spec: SettingSpec, value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in _TRUE:
            return True
        if text in _FALSE:
            return False
    raise InvalidSettingError(spec.key, "expected true or false")


def _bounded(spec: SettingSpec, number: float) -> None:
    if spec.minimum is not None and number < spec.minimum:
        raise InvalidSettingError(spec.key, f"must be at least {spec.minimum:g}")
    if spec.maximum is not None and number > spec.maximum:
        raise InvalidSettingError(spec.key, f"must be at most {spec.maximum:g}")


def _int(spec: SettingSpec, value: Any) -> int:
    number: int
    if isinstance(value, bool):
        raise InvalidSettingError(spec.key, "expected a whole number")
    if isinstance(value, int):
        number = value
    elif isinstance(value, float) and math.isfinite(value) and value.is_integer():
        number = int(value)
    elif isinstance(value, str) and value.strip().lstrip("-").isdigit():
        number = int(value.strip())
    else:
        raise InvalidSettingError(spec.key, "expected a whole number")
    _bounded(spec, number)
    return number


def _float(spec: SettingSpec, value: Any) -> float:
    if isinstance(value, bool):
        raise InvalidSettingError(spec.key, "expected a number")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise InvalidSettingError(spec.key, "expected a number") from None
    if not math.isfinite(number):
        raise InvalidSettingError(spec.key, "expected a finite number")
    _bounded(spec, number)
    return number


def _str(spec: SettingSpec, value: Any) -> str:
    if not isinstance(value, str):
        raise InvalidSettingError(spec.key, "expected text")
    return value


def _url(spec: SettingSpec, value: Any) -> str:
    text = _str(spec, value).strip()
    if not text:
        return ""
    parts = urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise InvalidSettingError(spec.key, "expected an http or https URL")
    return text


def _choice(spec: SettingSpec, value: Any) -> str:
    if not isinstance(value, str) or value not in spec.choices:
        raise InvalidSettingError(spec.key, f"expected one of {', '.join(spec.choices)}")
    return value


def _str_list(spec: SettingSpec, value: Any) -> list[str]:
    if isinstance(value, str):
        items: list[Any] = value.split(",")
    elif isinstance(value, list):
        items = value
    else:
        raise InvalidSettingError(spec.key, "expected a list of text")
    if not all(isinstance(item, str) for item in items):
        raise InvalidSettingError(spec.key, "expected a list of text")
    return [item.strip() for item in items if item.strip()]


def _mcp_servers(spec: SettingSpec, value: Any, *, stored: bool = False) -> list[dict[str, Any]]:
    # The mode's rules (A12: HTTP and SSE only on a server) live with the MCP integration.
    from spark import mode
    from spark.mcp_integration import servers as mcp_servers

    if not isinstance(value, list):
        raise InvalidSettingError(spec.key, "expected a list of servers")
    try:
        server = mode.is_server()
    except RuntimeError:
        server = False
    if stored:
        value = mcp_servers.stored_entries(value, server=server)
    names: set[str] = set()
    servers: list[dict[str, Any]] = []
    for entry in value:
        if not isinstance(entry, dict):
            raise InvalidSettingError(spec.key, "each server must be an object")
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            raise InvalidSettingError(spec.key, "each server needs a name")
        if name in names:
            raise InvalidSettingError(spec.key, f"server name {name!r} is repeated")
        if entry.get("transport") not in _MCP_TRANSPORTS:
            raise InvalidSettingError(
                spec.key, f"server {name!r} transport must be one of {', '.join(_MCP_TRANSPORTS)}"
            )
        try:
            checked = mcp_servers.validate_entry(entry, server=server)
        except mcp_servers.ServerEntryError as exc:
            raise InvalidSettingError(spec.key, str(exc)) from None
        names.add(name)
        servers.append(checked)
    return servers


def _policy_actions(spec: SettingSpec, value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        raise InvalidSettingError(spec.key, "expected a mapping of source category to action")
    actions: dict[str, str] = {}
    for category, action in value.items():
        if not isinstance(category, str) or not category.strip():
            raise InvalidSettingError(spec.key, "each source category needs a name")
        if action not in _POLICY_ACTIONS:
            raise InvalidSettingError(
                spec.key, f"action for {category!r} must be one of {', '.join(_POLICY_ACTIONS)}"
            )
        actions[category] = action
    return actions


def _tool_classes(spec: SettingSpec, value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        raise InvalidSettingError(spec.key, "expected a mapping of tool name to class")
    classes: dict[str, str] = {}
    for tool, cls in value.items():
        if not isinstance(tool, str) or not tool.strip():
            raise InvalidSettingError(spec.key, "each tool needs a name")
        if cls not in _TOOL_CLASSES:
            raise InvalidSettingError(
                spec.key, f"class for {tool!r} must be one of {', '.join(_TOOL_CLASSES)}"
            )
        classes[tool.strip()] = cls
    return classes


_COERCERS: dict[Kind, Callable[[SettingSpec, Any], Any]] = {
    Kind.BOOL: _bool,
    Kind.INT: _int,
    Kind.FLOAT: _float,
    Kind.STR: _str,
    Kind.URL: _url,
    Kind.CHOICE: _choice,
    Kind.STR_LIST: _str_list,
    Kind.MCP_SERVERS: _mcp_servers,
    Kind.POLICY_ACTIONS: _policy_actions,
    Kind.TOOL_CLASSES: _tool_classes,
}


# -- The registry ---------------------------------------------------------------

_I, _U, _S = Scope.INSTANCE, Scope.USER, Scope.STARTUP


def _toggle(key: str, scope: Scope = _I, default: bool = False) -> SettingSpec:
    return SettingSpec(key, Kind.BOOL, scope, default)


def _int_spec(
    key: str,
    default: int,
    minimum: float | None = 0,
    maximum: float | None = None,
    scope: Scope = _I,
) -> SettingSpec:
    return SettingSpec(key, Kind.INT, scope, default, minimum=minimum, maximum=maximum)


def _ratio(key: str, default: float) -> SettingSpec:
    return SettingSpec(key, Kind.FLOAT, _I, default, minimum=0.0, maximum=1.0)


def _text(key: str, default: str = "", scope: Scope = _I) -> SettingSpec:
    return SettingSpec(key, Kind.STR, scope, default)


def _pick(key: str, choices: Iterable[str], default: str, scope: Scope = _I) -> SettingSpec:
    return SettingSpec(key, Kind.CHOICE, scope, default, choices=tuple(choices))


def _secret(key: str, scope: Scope = _I) -> SettingSpec:
    return SettingSpec(key, Kind.STR, scope, "", secret=True)


_SPECS: tuple[SettingSpec, ...] = (
    # Start-up configuration (konfig only)
    _pick("mode", ("personal", "server"), "personal", _S),
    _secret("database.url", _S),
    SettingSpec("server.public_base_url", Kind.URL, _S, ""),
    _toggle("interface.ssl.enabled", _S),
    _int_spec("interface.session_timeout_minutes", 60, 1, None, _S),
    _pick("logging.level", ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"), "INFO", _S),
    _pick("logging.format", ("text", "json"), "text", _S),
    _int_spec("logging.retention_runs", 10, 1, None, _S),
    _toggle("daemon.enabled", _S),
    _int_spec("daemon.heartbeat_interval", 30, 1, None, _S),
    # The instance settings a hosted deployment owns (MP13; spark.instance_settings.locks)
    SettingSpec("deployment.locked_keys", Kind.STR_LIST, _S, []),
    # Default model (administrator); models come from named connections (M3)
    _pick("default_model.mode", ("default", "mandatory"), "default"),
    # MCP servers and tool policy (administrator)
    SettingSpec("mcp.servers", Kind.MCP_SERVERS, _I, []),
    SettingSpec(
        "tool_policy.actions",
        Kind.POLICY_ACTIONS,
        _I,
        {},
        description="Untrusted-content action per source category (A16).",
    ),
    _toggle("tool_permissions.auto_approve"),
    # Buttons (TB7): the administrator's class per tool (read, write, destructive) over
    # its default, and the tools switched off for buttons (spark.buttons.classes)
    SettingSpec(
        "buttons.tool_classes",
        Kind.TOOL_CLASSES,
        _I,
        {},
        description="A tool's class for buttons, over its default.",
    ),
    SettingSpec("buttons.disabled_tools", Kind.STR_LIST, _I, []),
    _toggle("prompt_inspection.enabled"),
    _pick("prompt_inspection.level", ("basic", "standard", "strict"), "standard"),
    _pick("prompt_inspection.action", ("block", "warn", "sanitize", "log_only"), "warn"),
    # Conversation behaviour (administrator)
    _ratio("conversation.rollup_threshold", 0.3),
    _ratio("conversation.rollup_summary_ratio", 0.3),
    _ratio("conversation.emergency_rollup_threshold", 0.95),
    _toggle("conversation.prompt_caching", default=True),
    # Built-in skills the administrator has switched off for every user (PC21)
    SettingSpec("skills.disabled_builtin", Kind.STR_LIST, _I, []),
    _int_spec("conversation.max_tool_iterations", 25, 1),
    _int_spec("conversation.max_tool_result_tokens", 4000, 1),
    # Agents and actions (administrator)
    _toggle("embedded_tools.agents.enabled"),
    _pick("embedded_tools.agents.default_mode", ("orchestrator", "chain"), "orchestrator"),
    _pick(
        "embedded_tools.agents.model_selection",
        ("same", "auto_select", "auto_select_approved"),
        "same",
    ),
    _int_spec("embedded_tools.agents.max_concurrent", 5, 1),
    _int_spec("embedded_tools.agents.max_iterations", 15, 1),
    _toggle("autonomous_actions.enabled"),
    _int_spec("autonomous_actions.max_concurrent", 3, 1),
    # Embedded tools (administrator)
    _toggle("embedded_tools.filesystem.enabled", default=True),
    _pick("embedded_tools.filesystem.mode", ("read", "read_write"), "read"),
    SettingSpec("embedded_tools.filesystem.allowed_paths", Kind.STR_LIST, _I, []),
    _toggle("embedded_tools.documents.enabled", default=True),
    _pick("embedded_tools.documents.mode", ("read", "read_write"), "read"),
    _int_spec("embedded_tools.documents.max_file_size_mb", 50, 1),
    _toggle("embedded_tools.archives.enabled", default=True),
    _pick("embedded_tools.archives.mode", ("list", "extract"), "list"),
    _toggle("embedded_tools.archives.create", default=True),
    _toggle("embedded_tools.web.enabled", default=True),
    _pick(
        "embedded_tools.web.search_engine",
        ("duckduckgo", "brave", "google", "bing", "searxng"),
        "duckduckgo",
    ),
    _secret("embedded_tools.web.brave_api_key"),
    _secret("embedded_tools.web.google_api_key"),
    _secret("embedded_tools.web.bing_api_key"),
    SettingSpec("embedded_tools.web.searxng_url", Kind.URL, _I, ""),
    _toggle("embedded_tools.system_commands.enabled"),
    _int_spec("embedded_tools.system_commands.timeout", 30, 1, 300),
    _int_spec("embedded_tools.system_commands.max_output_chars", 50000, 1),
    SettingSpec("embedded_tools.system_commands.blocked_commands", Kind.STR_LIST, _I, []),
    _toggle("embedded_tools.system_commands.require_approval", default=True),
    # Email integration (administrator)
    _toggle("embedded_tools.email.enabled"),
    _text("embedded_tools.email.host"),
    _int_spec("embedded_tools.email.port", 587, 1, 65535),
    _text("embedded_tools.email.username"),
    _secret("embedded_tools.email.password"),
    _text("embedded_tools.email.sender"),
    _toggle("embedded_tools.email.use_tls", default=True),
    _int_spec("embedded_tools.email.max_attachment_mb", 25, 1),
    _toggle("embedded_tools.email.require_approval", default=True),
    # Untrusted tool results: the action on an injection or jailbreak match, per source.
    # An administrator's policy on a server (instance settings, audited on change).
    *(
        _pick(f"embedded_tools.tool_results.{source}", ("mark", "warn", "withhold"), "warn")
        for source in ("web", "mcp", "documents", "agents", "files", "commands")
    ),
    # ElevenLabs integration (administrator)
    _pick("voice.engine", ("browser", "elevenlabs"), "browser"),
    _secret("voice.elevenlabs.api_key"),
    _pick(
        "voice.elevenlabs.model_id",
        ("eleven_flash_v2_5", "eleven_multilingual_v2", "eleven_v3"),
        "eleven_flash_v2_5",
    ),
    _int_spec("voice.elevenlabs.monthly_character_cap", 100000, 0),
    _toggle("voice.elevenlabs.cache_enabled", default=True),
    _int_spec("voice.elevenlabs.cache_max_mb", 200, 0),
    # Files (administrator; consumed by the file areas workstream)
    _int_spec("files.quota_mb", 1024, 0),
    _int_spec("files.max_upload_mb", 50, 1),
    # Chat: the largest request body of one chat send, in KB (POST /stream/chat and
    # POST /chat/{id}/api/send; administrator)
    _int_spec("chat.max_message_kb", 1024, 1, 10240),
    # Mail for warden's invitations, password resets and notices (administrator;
    # spark.identity.mail). An empty host leaves LinkCapture as warden's sender.
    _text("mail.smtp.host"),
    _int_spec("mail.smtp.port", 587, 1, 65535),
    _pick("mail.smtp.tls", ("starttls", "implicit", "none"), "starttls"),
    _text("mail.smtp.sender_address"),
    _text("mail.smtp.sender_name"),
    _text("mail.smtp.username"),
    _secret("mail.smtp.password"),
    # -- begin feat/0.3.0-mail-sending-role --
    # The mail transport: smtp (mail.smtp above) or ses_role, Amazon SES after assuming
    # the sending role (spark.mail.ses; the combination is checked by its settings_problem).
    _pick("mail.transport", ("smtp", "ses_role"), "smtp"),
    _text("mail.ses.role_arn"),
    _text("mail.ses.region"),
    _text("mail.ses.sender_address"),
    _text("mail.ses.sender_name"),
    _text("mail.ses.configuration_set"),
    _text("mail.ses.instance_id"),
    _secret("mail.ses.external_id"),
    # -- end feat/0.3.0-mail-sending-role --
    # Per-user preferences (A4)
    _text("default_model.model_id", "", _U),
    _text("conversation.global_instructions", "", _U),
    _pick("interface.theme", ("device", "light", "dark"), "device", _U),
    _text("voice.elevenlabs.default_voice_id", "", _U),
    _pick(
        "voice.interaction_mode",
        ("listen_along", "immersive", "listen_only"),
        "listen_along",
        _U,
    ),
    # begin feat/0.3.0-canned-prompt-suggestions: the model may suggest a canned prompt
    # unprompted (SC17); an explicit request works either way.
    _toggle("canned_prompts.suggest", _U, True),
    # end feat/0.3.0-canned-prompt-suggestions
    # begin feat/0.3.0-plan-rates: managed Bedrock plans (spark.plans.settings). Start-up
    # configuration set by the deployment; locked on hosted instances (MP13).
    _text("plans.rates_secret_arn", "", _S),
    _text("plans.client_secret_arn", "", _S),
    _text("plans.client_id", "", _S),
    # end feat/0.3.0-plan-rates
    # begin feat/0.3.0-plan-alerts-requests: plan alerts (MP10) are administrator settings;
    # the address plan requests go to (MP11) is start-up configuration, locked on hosted
    # instances like the other plans.* keys.
    _toggle("plans.alerts.50.enabled", _I, False),
    _toggle("plans.alerts.75.enabled", _I, True),
    _toggle("plans.alerts.90.enabled", _I, True),
    _toggle("plans.alerts.100.enabled", _I, True),
    _text("plans.alerts.recipients", "all_admins", _I),
    _text("plans.requests.to_address", "", _S),
    # end feat/0.3.0-plan-alerts-requests
)

_REGISTRY: dict[str, SettingSpec] = {s.key: s for s in _SPECS}
if len(_REGISTRY) != len(_SPECS):  # pragma: no cover - a programming error
    raise RuntimeError("a setting key is registered twice")


#: Instance settings named model connections replaced (M12). A server ignores stored
#: rows of them, quietly: start-up lists them once (:mod:`spark.connections.startup`).
RETIRED_PREFIXES: Final[tuple[str, ...]] = ("providers.", "models.offered")


def is_retired(key: str) -> bool:
    """Whether ``key`` is a setting named connections replaced."""
    return key.startswith(RETIRED_PREFIXES)


#: The instance settings row bootstrap writes once it has dealt with the Amazon Bedrock
#: connection (:mod:`spark.bootstrap.connections`). Bookkeeping, not a setting.
BOOTSTRAP_BEDROCK_MARKER: Final = "bootstrap.bedrock.seeded"

#: Keys SPARK itself keeps in ``instance_settings`` that are not settings. They have no
#: :class:`SettingSpec`, so :func:`spec` refuses them, and the settings API, the
#: administration page and the exports never list, read or set them. A stored row of
#: one is skipped quietly on load, with no warning.
INTERNAL_KEYS: Final[frozenset[str]] = frozenset({BOOTSTRAP_BEDROCK_MARKER})


#: Instance settings a deployment may not lock (MP13): pages other than the settings
#: pages show and change them as features (the MCP servers, built-in skills and
#: buttons pages), so :mod:`spark.instance_settings.locks` refuses them at start-up.
NOT_LOCKABLE: Final[frozenset[str]] = frozenset(
    {"mcp.servers", "skills.disabled_builtin", "buttons.tool_classes", "buttons.disabled_tools"}
)


def is_internal(key: str) -> bool:
    """Whether ``key`` is a row SPARK keeps for itself (:data:`INTERNAL_KEYS`), not a setting."""
    return key in INTERNAL_KEYS


def spec(key: str) -> SettingSpec:
    """The spec for ``key``; :class:`UnknownSettingError` if it is not registered."""
    try:
        return _REGISTRY[key]
    except KeyError:
        raise UnknownSettingError(key) from None


def is_known(key: str) -> bool:
    return key in _REGISTRY


def keys(scope: Scope | None = None) -> list[str]:
    """Every registered key, or those of one scope, in registry order."""
    return [s.key for s in _SPECS if scope is None or s.scope is scope]


def secret_keys() -> list[str]:
    return [s.key for s in _SPECS if s.secret]


_EMBEDDED_PREFIX = "embedded_tools."


# Result-action sources that belong to a local-only tool category.
RESULT_SOURCE_CATEGORIES: Mapping[str, str] = {"files": "filesystem", "commands": "system_commands"}


def is_offered(key: str) -> bool:
    """Whether this mode offers ``key``: a server has no settings for the local-only tools (A6).

    ``embedded_tools.<category>.*`` belongs to a tool category. The result actions
    (``embedded_tools.tool_results.<source>``) are offered in both modes, except the
    sources of local-only tools (files, commands), which follow their tool's category.
    """
    if not key.startswith(_EMBEDDED_PREFIX):
        return True
    # Settings describe the deployment: what the mode offers, whatever a user's role.
    from spark.tools.registry import ANY_ROLE, is_category_available

    category, _, rest = key[len(_EMBEDDED_PREFIX) :].partition(".")
    if category == "tool_results":
        tool_category = RESULT_SOURCE_CATEGORIES.get(rest.split(".", 1)[0])
        return tool_category is None or is_category_available(tool_category, permissions=ANY_ROLE)

    return is_category_available(category, permissions=ANY_ROLE)


def offered_keys(scope: Scope | None = None) -> list[str]:
    """The registry as this mode offers it: :func:`keys` without the keys of unavailable tools."""
    return [k for k in keys(scope) if is_offered(k)]


def coerce(key: str, value: Any, *, stored: bool = False) -> Any:
    """Validate ``value`` for ``key`` and return it in its stored form.

    Accepts the forms the settings page sends (``"true"``, numeric strings,
    comma-separated lists). Raises :class:`UnknownSettingError` or
    :class:`InvalidSettingError`.

    ``stored`` reads a value already in the database: for ``mcp.servers`` an entry
    the mode no longer accepts (a stdio server on a server) is ignored with a
    warning instead of refusing the whole list.
    """
    s = spec(key)
    if s.secret:
        if not isinstance(value, str):
            raise InvalidSettingError(key, "expected text")
        return value
    if s.kind is Kind.MCP_SERVERS:
        return _mcp_servers(s, value, stored=stored)
    return _COERCERS[s.kind](s, value)


def secret_name(key: str) -> str:
    """The secrets-store name for a secret key: the dotted key with its group, ``.`` as ``_``."""
    if not spec(key).secret:
        raise InvalidSettingError(key, "is not a secret")
    return key.replace(".", "_")


def legacy_secret_name(key: str) -> str:
    """The name SPARK 0.2 used: the dotted key without its group (``database.url`` was ``url``)."""
    if not spec(key).secret:
        raise InvalidSettingError(key, "is not a secret")
    return "_".join(key.split(".")[1:])
