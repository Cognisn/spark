"""The button definition and its validation (TB6 to TB10).

* A closed vocabulary at every level: an unknown key, kind or shape is refused with a
  message the model can act on.
* Labels are plain, short text; option ids are short words, unique in their set.
* Every bound call is checked against the tool's input schema, against the tools the
  sender has, and against the button policy: destructive and switched-off tools are
  refused at creation.
* Row column references are refused outside a table.
"""

from __future__ import annotations

from typing import Any

import pytest

from spark.buttons import classes, definition
from spark.buttons.definition import ButtonRefused, ButtonSetSpec

TOOLS: dict[str, dict[str, Any]] = {
    "web_search": {
        "name": "web_search",
        "inputSchema": {
            "type": "object",
            "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
            "required": ["query"],
        },
    },
    "get_document_tags": {
        "name": "get_document_tags",
        "inputSchema": {
            "type": "object",
            "properties": {"document_id": {"type": "string"}},
            "required": ["document_id"],
            "additionalProperties": False,
        },
    },
    "update_document_tags": {
        "name": "update_document_tags",
        "inputSchema": {
            "type": "object",
            "properties": {
                "document_id": {"type": "string"},
                "document_ids": {"type": "array", "items": {"type": "string"}},
                "tags": {"type": "array", "items": {"type": "string"}},
                "mode": {"type": "string", "enum": ["replace", "merge"]},
            },
            "required": ["tags"],
        },
    },
    "get_document_binary": {
        "name": "get_document_binary",
        "inputSchema": {
            "type": "object",
            "properties": {"document_id": {"type": "string"}, "format": {"type": "string"}},
        },
    },
    "delete_document": {"name": "delete_document", "inputSchema": {"type": "object"}},
    "run_command": {"name": "run_command", "inputSchema": {"type": "object"}},
}

POLICY = classes.policy(
    {
        "get_document_tags": "read",
        "update_document_tags": "write",
        "get_document_binary": "read",
    },
    [],
)


def _check(data: Any, policy: classes.ButtonPolicy = POLICY) -> ButtonSetSpec:
    return definition.validate(data, TOOLS, policy)


def _refused(data: Any, policy: classes.ButtonPolicy = POLICY) -> str:
    with pytest.raises(ButtonRefused) as caught:
        _check(data, policy)
    return str(caught.value)


def _call(tool: str = "web_search", **arguments: Any) -> dict[str, Any]:
    return {"tool": tool, "arguments": arguments or {"query": "cyber"}}


ACTION = {"kind": "action", "label": "Search again", "call": _call()}
TAGS = {"document_id": "doc-1"}
LIST_TOGGLE = {
    "kind": "toggle",
    "label": "Relevant",
    "list": {
        "read": {"tool": "get_document_tags", "arguments": TAGS},
        "path": ["tags"],
        "value": "relevant",
        "write": {
            "tool": "update_document_tags",
            "arguments": TAGS,
            "list_argument": "tags",
        },
    },
}
TOGGLE = {
    "kind": "toggle",
    "label": "Merge",
    "on": {"tool": "update_document_tags", "arguments": {"tags": ["a"], "mode": "merge"}},
    "off": {"tool": "update_document_tags", "arguments": {"tags": [], "mode": "merge"}},
    "state": {
        "call": {"tool": "get_document_tags", "arguments": TAGS},
        "path": ["tags", 0],
        "value": "a",
    },
}
OPEN = {
    "kind": "open",
    "label": "Open as PDF",
    "call": {"tool": "get_document_binary", "arguments": {"document_id": "doc-1"}},
    "link_path": ["url"],
}
JOB = {
    "id_path": ["job_id"],
    "status": {
        "tool": "get_document_binary",
        "arguments": {"format": "pdf"},
        "id_argument": "document_id",
    },
    "state_path": ["status"],
    "ready": "done",
    "failed": "failed",
    "link_path": ["url"],
}
REPLY = {"options": [{"id": "yes", "label": "Yes"}, {"id": "no", "label": "No"}]}


class TestShapes:
    def test_every_kind_is_accepted(self) -> None:
        spec = _check({"buttons": [ACTION, LIST_TOGGLE, TOGGLE, OPEN], "reply": REPLY})
        assert [b.kind for b in spec.buttons] == ["action", "toggle", "toggle", "open"]
        assert [b.tool_class for b in spec.buttons] == ["read", "write", "write", "read"]
        assert spec.reply is not None and not spec.reply.multi_select
        assert [o.id for o in spec.reply.options] == ["yes", "no"]

    def test_a_reply_set_alone_and_multi_select(self) -> None:
        spec = _check({"reply": {**REPLY, "multi_select": True}})
        assert spec.buttons == () and spec.reply is not None and spec.reply.multi_select

    @pytest.mark.parametrize(
        ("data", "words"),
        [
            ({}, "at least one"),
            ({"buttons": []}, "at least one"),
            ("buttons", "object"),
            ({"buttons": [ACTION], "html": "<b>"}, "html"),
            ({"buttons": [{**ACTION, "kind": "link"}]}, "kind"),
            ({"buttons": [{**ACTION, "onclick": "x()"}]}, "onclick"),
            ({"buttons": [{**ACTION, "label": ""}]}, "label"),
            ({"buttons": [{**ACTION, "label": "x" * 41}]}, "40"),
            ({"buttons": [{**ACTION, "label": "bad\u0007"}]}, "label"),
            ({"buttons": [{**ACTION, "call": {"tool": "web_search"}}]}, "arguments"),
            ({"buttons": [{**ACTION, "call": {**_call(), "url": "x"}}]}, "url"),
            ({"buttons": [ACTION] * 13}, "12"),
            ({"reply": {"options": []}}, "option"),
            ({"reply": {"options": [{"id": "a b", "label": "A"}]}}, "id"),
            ({"reply": {"options": [{"id": "a", "label": "A"}] * 2}}, "twice"),
            ({"reply": {"options": [{"id": f"o{i}", "label": "x"} for i in range(11)]}}, "10"),
            ({"reply": {**REPLY, "multi_select": "yes"}}, "multi_select"),
            ({"buttons": [{**OPEN, "link_path": []}]}, "path"),
            ({"buttons": [{**OPEN, "link_path": ["a"] * 9}]}, "path"),
            ({"buttons": [{**OPEN, "link_path": [{"a": 1}]}]}, "path"),
            ({"buttons": [{**ACTION, "targets": "query"}]}, "list"),
        ],
    )
    def test_refused_shapes(self, data: Any, words: str) -> None:
        assert words in _refused(data)

    def test_an_open_button_with_a_job(self) -> None:
        spec = _check({"buttons": [{**OPEN, "job": JOB}]})
        assert spec.buttons[0].job is not None and spec.buttons[0].job.ready == "done"
        given = {**JOB, "status": {**JOB["status"], "arguments": {"document_id": "x"}}}  # type: ignore[dict-item]
        assert "document_id" in _refused({"buttons": [{**OPEN, "job": given}]})
        assert "job" in _refused({"buttons": [{**ACTION, "job": JOB}]})

    def test_labels_are_plain_text(self) -> None:
        spec = _check({"buttons": [{**ACTION, "label": "  Tag   <b>this</b>  "}]})
        assert spec.buttons[0].label == "Tag <b>this</b>"


class TestCalls:
    def test_arguments_are_checked_against_the_input_schema(self) -> None:
        assert "query" in _refused({"buttons": [{**ACTION, "call": _call(limit=3)}]})
        assert "limit" in _refused({"buttons": [{**ACTION, "call": _call(query="x", limit="3")}]})
        bad = {"tool": "get_document_tags", "arguments": {"document_id": "d", "x": 1}}
        assert "x" in _refused({"buttons": [{**ACTION, "call": bad}]})
        mode = {"tool": "update_document_tags", "arguments": {"tags": [], "mode": "wipe"}}
        assert "mode" in _refused({"buttons": [{**ACTION, "call": mode}]})
        items = {"tool": "update_document_tags", "arguments": {"tags": [1]}}
        assert "tags" in _refused({"buttons": [{**ACTION, "call": items}]})

    def test_a_tool_the_sender_does_not_have(self) -> None:
        assert "not available" in _refused({"buttons": [{**ACTION, "call": _call("web_fetch")}]})

    def test_destructive_tools_are_refused_at_creation(self) -> None:
        for tool in ("run_command", "delete_document"):
            text = _refused({"buttons": [{**ACTION, "call": {"tool": tool, "arguments": {}}}]})
            assert "destructive" in text, tool
        # An MCP tool with no hints and no override is destructive.
        text = _refused({"buttons": [OPEN]}, classes.policy({"get_document_tags": "read"}, []))
        assert "get_document_binary" in text and "destructive" in text

    def test_a_switched_off_tool_is_refused(self) -> None:
        off = classes.policy({}, ["web_search"])
        assert "switched off" in _refused({"buttons": [ACTION]}, off)

    def test_every_call_of_a_toggle_is_checked(self) -> None:
        no_read = classes.policy({"update_document_tags": "write"}, [])
        assert "get_document_tags" in _refused({"buttons": [LIST_TOGGLE]}, no_read)
        assert "get_document_tags" in _refused({"buttons": [TOGGLE]}, no_read)

    def test_add_buttons_cannot_be_bound(self) -> None:
        tools = {**TOOLS, "add_buttons": {"name": "add_buttons", "inputSchema": {}}}
        data = {"buttons": [{**ACTION, "call": {"tool": "add_buttons", "arguments": {}}}]}
        with pytest.raises(ButtonRefused):
            definition.validate(data, tools, POLICY)

    def test_list_toggle_needs_an_array_argument_it_owns(self) -> None:
        write = dict(LIST_TOGGLE["list"]["write"])  # type: ignore[index]
        bad = {**LIST_TOGGLE, "list": {**LIST_TOGGLE["list"], "write": {**write, "list_argument": "document_id"}}}  # type: ignore[dict-item]
        assert "list" in _refused({"buttons": [bad]})
        given = {**write, "arguments": {**TAGS, "tags": ["x"]}}
        bad = {**LIST_TOGGLE, "list": {**LIST_TOGGLE["list"], "write": given}}  # type: ignore[dict-item]
        assert "tags" in _refused({"buttons": [bad]})

    def test_targets_count_items(self) -> None:
        bulk = {
            "kind": "action",
            "label": "Tag all",
            "call": {
                "tool": "update_document_tags",
                "arguments": {"document_ids": ["a", "b", "c"], "tags": ["relevant"]},
            },
            "targets": "document_ids",
        }
        spec = _check({"buttons": [bulk, ACTION]})
        assert [b.count for b in spec.buttons] == [3, 1]
        assert spec.buttons[0].needs_confirmation and not spec.buttons[1].needs_confirmation
        missing = {**bulk, "targets": "nothing"}
        assert "nothing" in _refused({"buttons": [missing]})


class TestRows:
    def test_column_references_only_inside_a_table(self) -> None:
        ref = {**ACTION, "call": _call(query={"$column": "title"})}
        assert "table" in _refused({"buttons": [ref]})

    def test_column_references_inside_a_table(self) -> None:
        ref = {**ACTION, "call": _call(query={"$column": "title"})}
        spec = definition.validate({"buttons": [ref]}, TOOLS, POLICY, columns={"title"})
        assert spec.buttons[0].calls()[0].arguments == {"query": {"$column": "title"}}
        assert "unknown" in str(
            pytest.raises(
                ButtonRefused,
                definition.validate,
                {"buttons": [{**ACTION, "call": _call(query={"$column": "nope"})}]},
                TOOLS,
                POLICY,
                columns={"title"},
            ).value
        )


class TestReading:
    def test_value_at_a_path(self) -> None:
        data = {"tags": ["a", "b"], "doc": {"versions": [{"url": "https://k.example.com/1"}]}}
        assert definition.value_at(data, ("tags",)) == ["a", "b"]
        assert definition.value_at(data, ("doc", "versions", 0, "url")) == "https://k.example.com/1"
        assert definition.value_at(data, ("doc", "missing")) is definition.MISSING
        assert definition.value_at(data, ("tags", 5)) is definition.MISSING
        assert definition.value_at(data, ("tags", "0")) is definition.MISSING

    def test_state_of_a_result(self) -> None:
        assert definition.is_on(["a", "relevant"], "relevant") is True
        assert definition.is_on(["a"], "relevant") is False
        assert definition.is_on("relevant", "relevant") is True
        assert definition.is_on(True, True) is True
        assert definition.is_on(definition.MISSING, "x") is None
        assert definition.is_on({"a": 1}, "x") is None

    def test_the_new_list(self) -> None:
        assert definition.toggled(["a", "b"], "c", on=True) == ["a", "b", "c"]
        assert definition.toggled(["a", "c", "b"], "c", on=False) == ["a", "b"]
        assert definition.toggled(["a", "c"], "c", on=True) == ["a", "c"]
        assert definition.toggled(["a", "c", "c"], "c", on=False) == ["a"]

    def test_the_schema_round_trip(self) -> None:
        spec = _check(
            {"buttons": [ACTION, LIST_TOGGLE, TOGGLE, {**OPEN, "job": JOB}], "reply": REPLY}
        )
        again = [definition.button_from_json(b.to_json()) for b in spec.buttons]
        assert [b.to_json() for b in again] == [b.to_json() for b in spec.buttons]


def test_the_schema_names_every_parameter() -> None:
    """The tool's input schema is the definition (the skill's coverage test reads it)."""
    schema = definition.INPUT_SCHEMA
    button = schema["properties"]["buttons"]["items"]
    assert set(button["properties"]) == {
        "kind",
        "label",
        "call",
        "targets",
        "on",
        "off",
        "state",
        "list",
        "link_path",
        "job",
    }
    assert set(button["properties"]["job"]["properties"]) == {
        "id_path",
        "status",
        "state_path",
        "ready",
        "failed",
        "link_path",
    }
    assert set(schema["properties"]["reply"]["properties"]) == {"options", "multi_select"}
    assert definition.KINDS == ("action", "toggle", "open")


def test_the_tool_is_documented() -> None:
    from pathlib import Path

    docs = Path(__file__).resolve().parents[1] / "src" / "spark" / "resources" / "tool_docs"
    text = (docs / "add_buttons.md").read_text(encoding="utf-8")
    index = (docs / "_index.md").read_text(encoding="utf-8")
    assert text.splitlines()[0] == "# add_buttons" and "`add_buttons`" in index
    schema = definition.INPUT_SCHEMA
    for parameter in schema["properties"]:
        assert f"| {parameter} |" in text, parameter
    for name in [
        *schema["properties"]["buttons"]["items"]["properties"],
        "options",
        "multi_select",
    ]:
        assert f"| {name} |" in text, name
    assert "—" not in text and "–" not in text  # no long dashes
