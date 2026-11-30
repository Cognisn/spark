"""The button definition: what the model may ask for, checked before anything is kept.

The model places buttons with the ``add_buttons`` tool (:data:`INPUT_SCHEMA` is its
input, and the definition). A set holds up to :data:`MAX_BUTTONS` action buttons and
at most one reply set:

* ``action``: one exact tool call (``call``: ``tool`` and ``arguments``). ``targets``
  may name the argument that lists the items it acts on; a write button acting on
  more than one item asks the user to confirm the count first (TB8).
* ``toggle``: on, off and a state check (TB9). Either ``on`` and ``off`` calls with a
  ``state`` (a read ``call``, a closed ``path`` into its JSON result and the ``value``
  that means on), or a ``list`` toggle for a write that replaces a whole list (such as
  a document's tags): its ``read`` call, ``path`` and ``value``, and a ``write`` call
  whose ``list_argument`` SPARK fills with the list read immediately before, with the
  one value added or removed.
* ``open``: a read call whose JSON result holds a document link at ``link_path``,
  opened in the preview pane (TB12). ``job`` covers a rendition that is still being
  made: the job id at ``id_path``, a ``status`` call that takes it as ``id_argument``,
  its state at ``state_path`` (``ready`` or ``failed``) and the link at ``link_path``.
* ``reply``: options (``id`` and ``label``) sent back to the model as the user's
  message; ``multi_select`` adds a Send button (TB10).

Everything is a closed vocabulary: an unknown key, kind or shape is refused with a
message the model can act on (:class:`ButtonRefused`). Labels are plain text of at most
:data:`MAX_LABEL` characters. Each bound call must be a tool the sender has now, with
arguments that fit its input schema, and a tool the button policy allows
(:mod:`spark.buttons.classes`): destructive and switched-off tools are refused here and
again at every click. An argument value ``{"$column": "<name>"}`` takes the value from
the button's table row; it is accepted only for a button inside a table (``columns``).
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Literal

from spark.buttons.classes import ButtonPolicy, ToolClass, strongest

__all__ = [
    "COLUMN_KEY",
    "INPUT_SCHEMA",
    "KINDS",
    "MAX_BUTTONS",
    "MAX_LABEL",
    "MAX_OPTIONS",
    "MISSING",
    "ActionButton",
    "ButtonRefused",
    "ButtonSetSpec",
    "Call",
    "Job",
    "ReplyOption",
    "ReplySpec",
    "button_from_json",
    "check_arguments",
    "is_on",
    "toggled",
    "validate",
    "value_at",
]

KINDS: Final = ("action", "toggle", "open")
MAX_BUTTONS: Final = 12
MAX_OPTIONS: Final = 10
MAX_LABEL: Final = 40
MAX_PATH: Final = 8
MAX_VALUE: Final = 200
COLUMN_KEY: Final = "$column"

_OPTION_ID: Final = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")
_CONTROL: Final = re.compile(r"[\x00-\x1f\x7f]")

Path = tuple[str | int, ...]
Scalar = str | int | bool


class ButtonRefused(ValueError):
    """The definition was refused; the message tells the model what to change."""


class _Missing:
    def __repr__(self) -> str:
        return "MISSING"


#: What :func:`value_at` returns when a path leads nowhere.
MISSING: Final = _Missing()

# -- The schema (the add_buttons input) ----------------------------------------------

_PATH_SCHEMA: Final = {
    "type": "array",
    "items": {"type": ["string", "integer"]},
    "description": "Keys and list positions into the call's JSON result.",
}
_SCALAR_SCHEMA: Final = {"type": ["string", "integer", "boolean"]}
_CALL_SCHEMA: Final = {
    "type": "object",
    "description": "One exact tool call: the tool's name and its arguments.",
    "properties": {"tool": {"type": "string"}, "arguments": {"type": "object"}},
    "required": ["tool", "arguments"],
}

INPUT_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "properties": {
        "buttons": {
            "type": "array",
            "description": f"Up to {MAX_BUTTONS} action buttons.",
            "items": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": list(KINDS)},
                    "label": {"type": "string", "description": f"At most {MAX_LABEL} characters."},
                    "call": _CALL_SCHEMA,
                    "targets": {
                        "type": "string",
                        "description": (
                            "action: the argument that lists the items the call acts on; "
                            "more than one asks the user to confirm first."
                        ),
                    },
                    "on": _CALL_SCHEMA,
                    "off": _CALL_SCHEMA,
                    "state": {
                        "type": "object",
                        "description": "toggle: the read call, path and value that mean on.",
                        "properties": {
                            "call": _CALL_SCHEMA,
                            "path": _PATH_SCHEMA,
                            "value": _SCALAR_SCHEMA,
                        },
                        "required": ["call", "path", "value"],
                    },
                    "list": {
                        "type": "object",
                        "description": (
                            "toggle of one value in a list that the write replaces whole "
                            "(for example a document's tags)."
                        ),
                        "properties": {
                            "read": _CALL_SCHEMA,
                            "path": _PATH_SCHEMA,
                            "value": _SCALAR_SCHEMA,
                            "write": {
                                "type": "object",
                                "properties": {
                                    "tool": {"type": "string"},
                                    "arguments": {"type": "object"},
                                    "list_argument": {"type": "string"},
                                },
                                "required": ["tool", "arguments", "list_argument"],
                            },
                        },
                        "required": ["read", "path", "value", "write"],
                    },
                    "link_path": {
                        **_PATH_SCHEMA,
                        "description": "open: where the document link is in the result.",
                    },
                    "job": {
                        "type": "object",
                        "description": "open: a rendition that may still be a job.",
                        "properties": {
                            "id_path": _PATH_SCHEMA,
                            "status": {
                                "type": "object",
                                "properties": {
                                    "tool": {"type": "string"},
                                    "arguments": {"type": "object"},
                                    "id_argument": {"type": "string"},
                                },
                                "required": ["tool", "arguments", "id_argument"],
                            },
                            "state_path": _PATH_SCHEMA,
                            "ready": _SCALAR_SCHEMA,
                            "failed": _SCALAR_SCHEMA,
                            "link_path": _PATH_SCHEMA,
                        },
                        "required": ["id_path", "status", "state_path", "ready", "link_path"],
                    },
                },
                "required": ["kind", "label"],
            },
        },
        "reply": {
            "type": "object",
            "description": "Options sent back to you as the user's message.",
            "properties": {
                "options": {
                    "type": "array",
                    "description": f"Up to {MAX_OPTIONS} options, each an id and a label.",
                    "items": {
                        "type": "object",
                        "properties": {"id": {"type": "string"}, "label": {"type": "string"}},
                        "required": ["id", "label"],
                    },
                },
                "multi_select": {
                    "type": "boolean",
                    "description": "Let the user choose several, then Send.",
                },
            },
            "required": ["options"],
        },
    },
}

# -- What a valid definition is -------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Call:
    """One exact tool call."""

    tool: str
    arguments: dict[str, Any]

    def to_json(self) -> dict[str, Any]:
        return {"tool": self.tool, "arguments": self.arguments}


@dataclass(frozen=True, slots=True)
class Job:
    """How an open button waits for a rendition still being made."""

    id_path: Path
    status: Call
    id_argument: str
    state_path: Path
    ready: Scalar
    failed: Scalar | None
    link_path: Path

    def to_json(self) -> dict[str, Any]:
        return {
            "id_path": list(self.id_path),
            "status": {**self.status.to_json(), "id_argument": self.id_argument},
            "state_path": list(self.state_path),
            "ready": self.ready,
            "failed": self.failed,
            "link_path": list(self.link_path),
        }


ButtonKind = Literal["action", "toggle", "open"]


@dataclass(frozen=True, slots=True)
class ActionButton:
    """A checked action, toggle or open button."""

    kind: ButtonKind
    label: str
    tool_class: ToolClass
    call: Call | None = None
    targets: str | None = None
    count: int = 1
    on: Call | None = None
    off: Call | None = None
    state: Call | None = None
    path: Path = ()
    value: Scalar | None = None
    list_argument: str | None = None
    link_path: Path = ()
    job: Job | None = None

    @property
    def is_list_toggle(self) -> bool:
        return self.kind == "toggle" and self.list_argument is not None

    @property
    def needs_confirmation(self) -> bool:
        """A write acting on more than one item asks first (TB8)."""
        return self.tool_class is not ToolClass.READ and self.count > 1

    @property
    def tool(self) -> str:
        """The tool the button is about: its call, else its write (a toggle)."""
        main = self.call or self.on
        return main.tool if main is not None else ""

    def calls(self) -> list[Call]:
        """Every call the button can make."""
        found = [c for c in (self.call, self.on, self.off, self.state) if c is not None]
        if self.job is not None:
            found.append(self.job.status)
        return found

    def to_json(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "kind": self.kind,
            "label": self.label,
            "tool_class": self.tool_class.value,
            "count": self.count,
        }
        for name in ("call", "on", "off", "state"):
            call = getattr(self, name)
            if call is not None:
                data[name] = call.to_json()
        if self.targets is not None:
            data["targets"] = self.targets
        if self.kind == "toggle":
            data["path"] = list(self.path)
            data["value"] = self.value
            data["list_argument"] = self.list_argument
        if self.kind == "open":
            data["link_path"] = list(self.link_path)
            data["job"] = self.job.to_json() if self.job is not None else None
        return data


@dataclass(frozen=True, slots=True)
class ReplyOption:
    id: str
    label: str


@dataclass(frozen=True, slots=True)
class ReplySpec:
    options: tuple[ReplyOption, ...]
    multi_select: bool = False

    def to_json(self) -> dict[str, Any]:
        return {
            "options": [{"id": o.id, "label": o.label} for o in self.options],
            "multi_select": self.multi_select,
        }


@dataclass(frozen=True, slots=True)
class ButtonSetSpec:
    """A checked set: its action buttons and its reply set."""

    buttons: tuple[ActionButton, ...] = ()
    reply: ReplySpec | None = None
    notes: list[str] = field(default_factory=list)


# -- Checking -------------------------------------------------------------------------


def _object(value: Any, where: str, allowed: Collection[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ButtonRefused(f"{where} must be an object.")
    unknown = sorted(str(k) for k in value if k not in allowed)
    if unknown:
        raise ButtonRefused(
            f"{where} has unknown fields: {', '.join(unknown)}. "
            f"Use only: {', '.join(sorted(allowed))}."
        )
    return value


def _label(value: Any, where: str) -> str:
    if not isinstance(value, str):
        raise ButtonRefused(f"{where} label must be text.")
    if _CONTROL.search(value.replace(" ", " ")):
        raise ButtonRefused(f"{where} label must be plain text on one line.")
    text = " ".join(value.split())
    if not text:
        raise ButtonRefused(f"{where} needs a label.")
    if len(text) > MAX_LABEL:
        raise ButtonRefused(f"{where} label must be at most {MAX_LABEL} characters.")
    return text


def _path(value: Any, where: str) -> Path:
    if (
        not isinstance(value, list)
        or not 1 <= len(value) <= MAX_PATH
        or not all(
            (isinstance(p, str) and 0 < len(p) <= MAX_VALUE)
            or (isinstance(p, int) and not isinstance(p, bool) and p >= 0)
            for p in value
        )
    ):
        raise ButtonRefused(
            f"{where} must be a path: a list of 1 to {MAX_PATH} keys (text) or list "
            "positions (whole numbers)."
        )
    return tuple(value)


def _scalar(value: Any, where: str) -> Scalar:
    if isinstance(value, bool) or (isinstance(value, int)):
        return value
    if isinstance(value, str) and len(value) <= MAX_VALUE:
        return value
    raise ButtonRefused(
        f"{where} must be text (at most {MAX_VALUE} characters), a number or true or false."
    )


_TYPES: Final[Mapping[str, Any]] = {
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "array": lambda v: isinstance(v, list),
    "object": lambda v: isinstance(v, dict),
    "null": lambda v: v is None,
}


def _is_column(value: Any) -> bool:
    return isinstance(value, dict) and set(value) == {COLUMN_KEY}


def check_arguments(value: Any, schema: Any, where: str = "arguments") -> str | None:
    """Why ``value`` does not fit ``schema`` (a JSON Schema subset: type, enum,
    properties, required, additionalProperties false, items), or None when it fits.
    A row column reference fits any schema; its value is checked when it is known."""
    if _is_column(value) or not isinstance(schema, Mapping):
        return None
    expected = schema.get("type")
    if expected is not None:
        types = expected if isinstance(expected, list) else [expected]
        known = [t for t in types if t in _TYPES]
        if known and not any(_TYPES[t](value) for t in known):
            return f"{where} must be {' or '.join(known)}"
    enum = schema.get("enum")
    if isinstance(enum, list) and value not in enum:
        return f"{where} must be one of {', '.join(map(str, enum))}"
    if isinstance(value, dict):
        props = schema.get("properties")
        props = props if isinstance(props, Mapping) else {}
        required = schema.get("required")
        for name in required if isinstance(required, list) else []:
            if name not in value:
                return f"{where} needs {name}"
        if schema.get("additionalProperties") is False:
            extra = sorted(k for k in value if k not in props)
            if extra:
                return f"{where} does not take {', '.join(extra)}"
        for key, item in value.items():
            problem = check_arguments(item, props.get(key), f"{key}")
            if problem:
                return problem
    if isinstance(value, list):
        for index, item in enumerate(value):
            problem = check_arguments(item, schema.get("items"), f"{where}[{index}]")
            if problem:
                return problem
    return None


def _columns_used(value: Any) -> list[str]:
    if _is_column(value):
        return [str(value[COLUMN_KEY])]
    if isinstance(value, dict):
        return [c for item in value.values() for c in _columns_used(item)]
    if isinstance(value, list):
        return [c for item in value for c in _columns_used(item)]
    return []


class _Checker:
    def __init__(
        self,
        tools: Mapping[str, Mapping[str, Any]],
        policy: ButtonPolicy,
        columns: Collection[str] | None,
    ) -> None:
        self.tools = tools
        self.policy = policy
        self.columns = columns

    def call(
        self, value: Any, where: str, extra: Collection[str] = (), keys: Collection[str] = ()
    ) -> tuple[Call, ToolClass, dict[str, Any]]:
        data = _object(value, where, {"tool", "arguments", *keys})
        tool = data.get("tool")
        if not isinstance(tool, str) or not tool:
            raise ButtonRefused(f"{where} needs the tool's name.")
        if "arguments" not in data:
            raise ButtonRefused(f"{where} needs arguments (an object, empty for none).")
        arguments = data["arguments"]
        if not isinstance(arguments, dict):
            raise ButtonRefused(f"{where} arguments must be an object.")
        definition = self.tools.get(tool)
        if definition is None:
            raise ButtonRefused(
                f"{where}: the tool {tool} is not available to the user in this "
                "conversation, so a button cannot run it."
            )
        refusal = self.policy.refusal(tool, definition)
        if refusal is not None:
            raise ButtonRefused(f"{where}: {refusal}")
        for column in _columns_used(arguments):
            if self.columns is None:
                raise ButtonRefused(
                    f"{where}: a row column reference works only for a button inside a table."
                )
            if column not in self.columns:
                raise ButtonRefused(f"{where}: the column {column} is unknown.")
        schema = definition.get("inputSchema") or definition.get("input_schema") or {}
        filled = {**arguments, **{name: _placeholder(schema, name) for name in extra}}
        problem = check_arguments(filled, schema)
        if problem:
            raise ButtonRefused(f"{where} for {tool}: {problem}.")
        return Call(tool, dict(arguments)), self.policy.tool_class(tool, definition), data

    def button(self, value: Any, index: int) -> ActionButton:
        where = f"Button {index + 1}"
        data = _object(
            value,
            where,
            {"kind", "label", "call", "targets", "on", "off", "state", "list", "link_path", "job"},
        )
        kind = data.get("kind")
        if kind not in KINDS:
            raise ButtonRefused(f"{where} kind must be one of {', '.join(KINDS)}.")
        label = _label(data.get("label"), where)
        allowed = {
            "action": {"kind", "label", "call", "targets"},
            "toggle": {"kind", "label", "on", "off", "state", "list"},
            "open": {"kind", "label", "call", "link_path", "job"},
        }[kind]
        _object(data, f"{where} ({kind})", allowed)
        if kind == "action":
            return self._action(data, where, label)
        if kind == "toggle":
            return self._toggle(data, where, label)
        return self._open(data, where, label)

    def _action(self, data: dict[str, Any], where: str, label: str) -> ActionButton:
        call, cls, _ = self.call(data.get("call"), f"{where} call")
        targets = data.get("targets")
        count = 1
        if targets is not None:
            if not isinstance(targets, str) or targets not in call.arguments:
                raise ButtonRefused(
                    f"{where} targets must name one of the call's arguments: {targets}."
                )
            items = call.arguments[targets]
            if not isinstance(items, list):
                raise ButtonRefused(f"{where} targets must name an argument that is a list.")
            count = len(items)
        return ActionButton("action", label, cls, call=call, targets=targets, count=count)

    def _toggle(self, data: dict[str, Any], where: str, label: str) -> ActionButton:
        if "list" in data:
            if any(k in data for k in ("on", "off", "state")):
                raise ButtonRefused(
                    f"{where}: a list toggle takes list only, not on, off or state."
                )
            spec = _object(data["list"], f"{where} list", {"read", "path", "value", "write"})
            read, read_cls, _ = self.call(spec.get("read"), f"{where} list read")
            write_data = spec.get("write")
            name = write_data.get("list_argument") if isinstance(write_data, dict) else None
            if not isinstance(name, str) or not name:
                raise ButtonRefused(f"{where} list write needs list_argument.")
            write, write_cls, _ = self.call(
                write_data, f"{where} list write", extra=(name,), keys=("list_argument",)
            )
            if name in write.arguments:
                raise ButtonRefused(
                    f"{where} list write: leave {name} out of the arguments; SPARK fills it."
                )
            schema = self.tools[write.tool].get("inputSchema") or {}
            prop = (schema.get("properties") or {}).get(name) if isinstance(schema, dict) else None
            if not isinstance(prop, dict) or prop.get("type") != "array":
                raise ButtonRefused(
                    f"{where} list write: {name} must be one of {write.tool}'s list arguments."
                )
            return ActionButton(
                "toggle",
                label,
                strongest([read_cls, write_cls]),
                on=write,
                state=read,
                path=_path(spec.get("path"), f"{where} list path"),
                value=_scalar(spec.get("value"), f"{where} list value"),
                list_argument=name,
            )
        for part in ("on", "off", "state"):
            if part not in data:
                raise ButtonRefused(f"{where}: a toggle needs on, off and state (or list).")
        on, on_cls, _ = self.call(data["on"], f"{where} on")
        off, off_cls, _ = self.call(data["off"], f"{where} off")
        state = _object(data["state"], f"{where} state", {"call", "path", "value"})
        read, read_cls, _ = self.call(state.get("call"), f"{where} state call")
        return ActionButton(
            "toggle",
            label,
            strongest([on_cls, off_cls, read_cls]),
            on=on,
            off=off,
            state=read,
            path=_path(state.get("path"), f"{where} state path"),
            value=_scalar(state.get("value"), f"{where} state value"),
        )

    def _open(self, data: dict[str, Any], where: str, label: str) -> ActionButton:
        call, cls, _ = self.call(data.get("call"), f"{where} call")
        link = _path(data.get("link_path"), f"{where} link_path")
        job = None
        classes = [cls]
        if data.get("job") is not None:
            spec = _object(
                data["job"],
                f"{where} job",
                {"id_path", "status", "state_path", "ready", "failed", "link_path"},
            )
            status_data = spec.get("status")
            id_argument = status_data.get("id_argument") if isinstance(status_data, dict) else None
            if not isinstance(id_argument, str) or not id_argument:
                raise ButtonRefused(f"{where} job status needs id_argument.")
            status, status_cls, _ = self.call(
                status_data, f"{where} job status", extra=(id_argument,), keys=("id_argument",)
            )
            if id_argument in status.arguments:
                raise ButtonRefused(
                    f"{where} job status: leave {id_argument} out of the arguments; SPARK "
                    "fills it with the job id."
                )
            failed = spec.get("failed")
            job = Job(
                id_path=_path(spec.get("id_path"), f"{where} job id_path"),
                status=status,
                id_argument=id_argument,
                state_path=_path(spec.get("state_path"), f"{where} job state_path"),
                ready=_scalar(spec.get("ready"), f"{where} job ready"),
                failed=None if failed is None else _scalar(failed, f"{where} job failed"),
                link_path=_path(spec.get("link_path"), f"{where} job link_path"),
            )
            classes.append(status_cls)
        return ActionButton("open", label, strongest(classes), call=call, link_path=link, job=job)

    def reply(self, value: Any) -> ReplySpec:
        data = _object(value, "reply", {"options", "multi_select"})
        options = data.get("options")
        if not isinstance(options, list) or not options:
            raise ButtonRefused("reply needs at least one option.")
        if len(options) > MAX_OPTIONS:
            raise ButtonRefused(f"reply has at most {MAX_OPTIONS} options.")
        found: list[ReplyOption] = []
        for index, item in enumerate(options):
            where = f"Reply option {index + 1}"
            option = _object(item, where, {"id", "label"})
            oid = option.get("id")
            if not isinstance(oid, str) or not _OPTION_ID.match(oid):
                raise ButtonRefused(
                    f"{where} id must be 1 to 40 letters, digits, dots, dashes or underscores."
                )
            if any(o.id == oid for o in found):
                raise ButtonRefused(f"{where}: the id {oid} is used twice.")
            found.append(ReplyOption(oid, _label(option.get("label"), where)))
        multi = data.get("multi_select", False)
        if not isinstance(multi, bool):
            raise ButtonRefused("reply multi_select must be true or false.")
        return ReplySpec(tuple(found), multi)


def _placeholder(schema: Any, name: str) -> Any:
    """A stand-in for an argument SPARK fills (a list, a job id) while checking the rest."""
    props = schema.get("properties") if isinstance(schema, Mapping) else None
    prop = props.get(name) if isinstance(props, Mapping) else None
    kind = prop.get("type") if isinstance(prop, Mapping) else None
    return {"array": [], "integer": 0, "number": 0, "boolean": False}.get(str(kind), "")


def validate(
    data: Any,
    tools: Mapping[str, Mapping[str, Any]],
    policy: ButtonPolicy,
    *,
    columns: Collection[str] | None = None,
) -> ButtonSetSpec:
    """Check an ``add_buttons`` input against the tools the sender has (``tools``, by
    name) and the button policy. ``columns`` are the table's columns for a button
    inside a table (None in a chat message). Raises :class:`ButtonRefused`."""
    checker = _Checker(tools, policy, columns)
    body = _object(data, "The buttons", {"buttons", "reply"})
    raw = body.get("buttons", [])
    if not isinstance(raw, list):
        raise ButtonRefused("buttons must be a list.")
    if len(raw) > MAX_BUTTONS:
        raise ButtonRefused(f"A set has at most {MAX_BUTTONS} buttons.")
    buttons = tuple(checker.button(item, i) for i, item in enumerate(raw))
    reply = checker.reply(body["reply"]) if body.get("reply") is not None else None
    if not buttons and reply is None:
        raise ButtonRefused("Give at least one button or a reply set.")
    return ButtonSetSpec(buttons, reply)


# -- Reading what is kept -------------------------------------------------------------


def _call_from(data: Any) -> Call | None:
    if not isinstance(data, dict):
        return None
    return Call(str(data["tool"]), dict(data.get("arguments") or {}))


def button_from_json(data: Mapping[str, Any]) -> ActionButton:
    """A kept button from its JSON (:meth:`ActionButton.to_json`)."""
    job_data = data.get("job")
    job = None
    if isinstance(job_data, dict):
        status = job_data["status"]
        job = Job(
            id_path=tuple(job_data["id_path"]),
            status=Call(str(status["tool"]), dict(status.get("arguments") or {})),
            id_argument=str(status["id_argument"]),
            state_path=tuple(job_data["state_path"]),
            ready=job_data["ready"],
            failed=job_data.get("failed"),
            link_path=tuple(job_data["link_path"]),
        )
    kind = str(data["kind"])
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind}")
    return ActionButton(
        kind=kind,  # type: ignore[arg-type]
        label=str(data["label"]),
        tool_class=ToolClass(str(data["tool_class"])),
        call=_call_from(data.get("call")),
        targets=data.get("targets"),
        count=int(data.get("count", 1)),
        on=_call_from(data.get("on")),
        off=_call_from(data.get("off")),
        state=_call_from(data.get("state")),
        path=tuple(data.get("path") or ()),
        value=data.get("value"),
        list_argument=data.get("list_argument"),
        link_path=tuple(data.get("link_path") or ()),
        job=job,
    )


def value_at(data: Any, path: Sequence[str | int]) -> Any:
    """The value at ``path`` in a JSON value (keys into objects, positions into lists),
    or :data:`MISSING`."""
    current = data
    for step in path:
        if isinstance(step, str) and isinstance(current, dict) and step in current:
            current = current[step]
        elif (
            isinstance(step, int)
            and not isinstance(step, bool)
            and isinstance(current, list)
            and 0 <= step < len(current)
        ):
            current = current[step]
        else:
            return MISSING
    return current


def is_on(found: Any, value: Any) -> bool | None:
    """Whether a state read says on: ``value`` is in the list, or equals the scalar.
    None when the state cannot be told (nothing there, or an object)."""
    if found is MISSING or isinstance(found, dict):
        return None
    if isinstance(found, list):
        return value in found
    return bool(found == value and type(found) is type(value))


def toggled(current: Sequence[Any], value: Any, *, on: bool) -> list[Any]:
    """``current`` with ``value`` added once (``on``) or every copy removed."""
    kept = [item for item in current if item != value]
    if on:
        return list(current) if value in current else [*current, value]
    return kept
