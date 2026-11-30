"""Tool classes for buttons (TB7): every built-in tool classed in code, MCP tools from
their hints with the specification's defaults, the administrator's overrides and the
per-tool switch."""

from __future__ import annotations

from typing import Any

import pytest

from spark.buttons import classes
from spark.buttons.classes import ToolClass
from spark.tools.registry import TOOL_CATEGORIES


def test_every_built_in_tool_has_a_class() -> None:
    names = {name for tools in TOOL_CATEGORIES.values() for name in tools}
    names |= {"spawn_agent", "list_provider_models"}
    missing = sorted(n for n in names if classes.builtin_class(n) is None)
    assert missing == []


@pytest.mark.parametrize(
    ("annotations", "expected"),
    [
        (None, ToolClass.DESTRUCTIVE),
        ({}, ToolClass.DESTRUCTIVE),
        ({"readOnlyHint": True}, ToolClass.READ),
        ({"readOnlyHint": True, "destructiveHint": True}, ToolClass.READ),
        ({"readOnlyHint": False}, ToolClass.DESTRUCTIVE),
        ({"destructiveHint": False}, ToolClass.WRITE),
        ({"readOnlyHint": False, "destructiveHint": False}, ToolClass.WRITE),
        ({"destructiveHint": True}, ToolClass.DESTRUCTIVE),
        ({"readOnlyHint": "yes"}, ToolClass.DESTRUCTIVE),
        ("readOnlyHint", ToolClass.DESTRUCTIVE),
    ],
)
def test_mcp_hints_follow_the_specification_defaults(annotations: Any, expected: ToolClass) -> None:
    assert classes.hint_class(annotations) is expected
    assert classes.default_class("kvasir_tool", {"annotations": annotations}) is expected


def test_built_in_classes_are_not_taken_from_hints() -> None:
    hinted = {"annotations": {"readOnlyHint": True}}
    assert classes.default_class("run_command", hinted) is ToolClass.DESTRUCTIVE
    assert classes.default_class("web_search") is ToolClass.READ
    assert classes.default_class("store_memory") is ToolClass.WRITE


def test_overrides_and_switches() -> None:
    p = classes.policy(
        {"get_document_tags": "read", "update_document_tags": "write", "web_search": "bogus"},
        ["web_fetch"],
    )
    assert p.tool_class("get_document_tags") is ToolClass.READ
    assert p.tool_class("update_document_tags") is ToolClass.WRITE
    assert p.tool_class("web_search") is ToolClass.READ  # an invalid override is ignored
    assert p.tool_class("other_mcp_tool") is ToolClass.DESTRUCTIVE
    assert p.refusal("get_document_tags") is None
    assert "switched off" in str(p.refusal("web_fetch"))
    assert "destructive" in str(p.refusal("other_mcp_tool"))
    assert "cannot run" in str(p.refusal("add_buttons"))
    # An administrator can class a built-in tool destructive, or a destructive one write.
    p = classes.policy({"web_search": "destructive", "delete_memory": "write"}, [])
    assert p.refusal("web_search") is not None
    assert p.refusal("delete_memory") is None


def test_add_buttons_is_never_bound_even_when_overridden() -> None:
    p = classes.policy({"add_buttons": "read"}, [])
    assert p.refusal("add_buttons") is not None


def test_strongest() -> None:
    assert classes.strongest([]) is ToolClass.READ
    assert classes.strongest([ToolClass.READ, ToolClass.WRITE]) is ToolClass.WRITE
    assert classes.strongest([ToolClass.DESTRUCTIVE, ToolClass.READ]) is ToolClass.DESTRUCTIVE


def test_policy_reads_the_settings_when_none_are_given(monkeypatch: pytest.MonkeyPatch) -> None:
    from spark.instance_settings import accessor

    values = {
        classes.CLASSES_SETTING: {"kvasir_read": "read"},
        classes.DISABLED_SETTING: ["web_search"],
    }

    class Source:
        def get(self, key: str) -> Any:
            return values[key]

    monkeypatch.setattr(accessor, "_source", Source())
    p = classes.policy()
    assert p.tool_class("kvasir_read") is ToolClass.READ
    assert p.disabled == frozenset({"web_search"})
    monkeypatch.setattr(accessor, "_source", None)
    assert classes.policy() == classes.ButtonPolicy({}, frozenset())
