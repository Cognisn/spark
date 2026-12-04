"""Tool classes: read, write or destructive, and which tools a button may run (TB7).

Every tool SPARK can call is in one class:

* ``read``: looks something up and changes nothing a person would miss;
* ``write``: changes something that a person can see and put back (a tag, a new file);
* ``destructive``: removes, overwrites, sends, publishes, shares or runs code, or
  anything SPARK cannot judge.

A button may run read and write tools only. Built-in tools are classed here, in
:data:`BUILTIN_CLASSES` (a test fails when a built-in tool has no class). An MCP tool
takes its class from the hints its server gives (``readOnlyHint`` and
``destructiveHint`` in the tool's ``annotations``), with the MCP specification's
defaults: a tool that is not marked read-only is assumed to change things, and a tool
that changes things is assumed destructive unless it says otherwise, so a tool without
hints is ``destructive``. (conduit 0.1.0 does not pass a tool's annotations on, so today
every MCP tool arrives without hints; an administrator classes the ones buttons should
use.)

An administrator can override any tool's class (:data:`CLASSES_SETTING`) and switch
off button use for any tool (:data:`DISABLED_SETTING`). Both are instance settings,
audited on every change like any other; personal mode keeps them in ``config.yaml``
through Settings. Overrides are by tool name, as the model sees it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final

__all__ = [
    "BUILTIN_CLASSES",
    "CLASSES_SETTING",
    "DISABLED_SETTING",
    "NEVER_BOUND",
    "ButtonPolicy",
    "ToolClass",
    "builtin_class",
    "default_class",
    "hint_class",
    "policy",
    "strongest",
]


class ToolClass(StrEnum):
    """What running a tool can do."""

    READ = "read"
    WRITE = "write"
    DESTRUCTIVE = "destructive"


_RANK: Final = {ToolClass.READ: 0, ToolClass.WRITE: 1, ToolClass.DESTRUCTIVE: 2}

#: The instance setting holding the administrator's overrides: tool name -> class.
CLASSES_SETTING: Final = "buttons.tool_classes"
#: The instance setting listing the tools switched off for buttons.
DISABLED_SETTING: Final = "buttons.disabled_tools"

#: Tools no button ever runs, whatever their class: placing buttons is the model's.
NEVER_BOUND: Final = frozenset({"add_buttons"})

_R, _W, _D = ToolClass.READ, ToolClass.WRITE, ToolClass.DESTRUCTIVE

#: Every built-in tool's class.
BUILTIN_CLASSES: Final[Mapping[str, ToolClass]] = {
    # filesystem (personal mode only)
    "read_file": _R,
    "list_directory": _R,
    "search_files": _R,
    "get_file_info": _R,
    "find_in_file": _R,
    "get_directory_tree": _R,
    "write_file": _D,  # overwrites a file in place
    # documents and the user's own files
    "read_word": _R,
    "read_excel": _R,
    "read_pdf": _R,
    "read_powerpoint": _R,
    "list_my_files": _R,
    "read_my_file": _R,
    "show_document": _R,
    "create_word": _W,
    "create_excel": _W,
    "create_powerpoint": _W,
    "create_pdf": _W,
    "create_chart": _W,
    "create_diagram": _W,
    "create_table": _W,  # feat/0.3.0-tables (wave 40)
    # archives
    "list_archive": _R,
    "extract_archive": _W,
    "create_zip": _W,
    # web
    "web_search": _R,
    "web_fetch": _R,
    # system commands run anything
    "run_command": _D,
    # memory
    "store_memory": _W,
    "query_memory": _R,
    "list_memories": _R,
    "delete_memory": _D,
    # email sends
    "send_email": _D,
    "draft_email": _W,
    # skills
    "use_skill": _R,
    "read_skill_resource": _R,
    "create_skill": _D,  # writes into the folder every user shares
    "update_skill": _D,
    # knowledge
    "query_knowledge_graph": _R,
    # core
    "get_current_datetime": _R,
    "get_tool_documentation": _R,
    "add_buttons": _D,  # never bound (NEVER_BOUND)
    # agents run a model with tools of their own
    "spawn_agent": _D,
    "list_provider_models": _R,
    # projects: the changes are cards the user confirms
    "create_project": _W,
    "suggest_project": _W,
    "update_project": _W,
    "move_conversation_to_project": _W,
    # canned prompts: a proposal is a card the user saves; nothing is written here
    "propose_canned_prompt": _R,
    "list_canned_prompts": _R,
    "recent_user_prompts": _R,
}


def strongest(classes: Iterable[ToolClass]) -> ToolClass:
    """The class of several calls together: the strongest of them (read when none)."""
    return max(classes, key=_RANK.__getitem__, default=ToolClass.READ)


def builtin_class(name: str) -> ToolClass | None:
    """A built-in tool's class, or None for a tool SPARK does not provide."""
    return BUILTIN_CLASSES.get(name)


def hint_class(annotations: Any) -> ToolClass:
    """An MCP tool's class from its hints, with the specification's defaults.

    ``readOnlyHint`` true: read. Otherwise the tool may change things, and it is
    destructive unless ``destructiveHint`` is false (write). No hints: destructive.
    """
    hints = annotations if isinstance(annotations, Mapping) else {}
    if hints.get("readOnlyHint") is True:
        return ToolClass.READ
    if hints.get("destructiveHint") is False:
        return ToolClass.WRITE
    return ToolClass.DESTRUCTIVE


def default_class(name: str, definition: Mapping[str, Any] | None = None) -> ToolClass:
    """A tool's class before any override: SPARK's own for a built-in tool, else from
    the MCP tool's hints (``annotations`` in its definition)."""
    known = builtin_class(name)
    if known is not None:
        return known
    return hint_class((definition or {}).get("annotations"))


def _overrides(value: Any) -> dict[str, ToolClass]:
    found: dict[str, ToolClass] = {}
    if isinstance(value, Mapping):
        for tool, cls in value.items():
            try:
                found[str(tool)] = ToolClass(str(cls))
            except ValueError:
                continue
    return found


@dataclass(frozen=True, slots=True)
class ButtonPolicy:
    """The administrator's overrides and switches, as one snapshot."""

    overrides: Mapping[str, ToolClass]
    disabled: frozenset[str]

    def tool_class(self, name: str, definition: Mapping[str, Any] | None = None) -> ToolClass:
        """A tool's class now: the administrator's override, else its default."""
        override = self.overrides.get(name)
        return override if override is not None else default_class(name, definition)

    def refusal(self, name: str, definition: Mapping[str, Any] | None = None) -> str | None:
        """Why a button may not run ``name`` now, or None when it may."""
        if name in NEVER_BOUND:
            return f"A button cannot run {name}."
        if name in self.disabled:
            return f"The administrator has switched off buttons for {name}."
        if self.tool_class(name, definition) is ToolClass.DESTRUCTIVE:
            return (
                f"{name} is classed destructive, and a button can only run read or write "
                "tools. Ask the user to do this in the conversation instead."
            )
        return None


def _setting(key: str) -> Any:
    try:
        from spark.instance_settings import accessor

        return accessor.get(key)
    except Exception:  # noqa: BLE001 - an unconfigured process has no overrides
        return None


def policy(
    overrides: Mapping[str, Any] | None = None, disabled: Iterable[str] | None = None
) -> ButtonPolicy:
    """The policy now: the given values, else the instance settings (none when unset)."""
    raw_overrides = overrides if overrides is not None else _setting(CLASSES_SETTING)
    raw_disabled = disabled if disabled is not None else _setting(DISABLED_SETTING)
    names = raw_disabled if isinstance(raw_disabled, (list, tuple, set, frozenset)) else ()
    return ButtonPolicy(_overrides(raw_overrides), frozenset(str(n) for n in names))
