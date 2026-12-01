"""Buttons in tables, checked and read without a database (spark.tables.buttons).

* Each buttons column goes through the buttons validator with the sender's tools and the
  policy: a tool they lack, a destructive tool and an unknown column are refused with a
  message naming the column; ``$column`` is accepted only inside a table.
* Each row gets its own buttons, every column reference replaced by the row's value
  (hidden columns included) and checked again against the tool's schema; a row with no
  value for a column a button uses has no such button, and the model is told.
* Row and button caps; table-level buttons take only their targets from a column.
* Views give each saved button's label, class, whether the viewer may use it and why
  not, per role and kind (Read-only members: read buttons only).
* State reads cover exactly the buttons given (the rows on screen), share one read per
  distinct call, are kept briefly and read again on a fresh request; a Read-only member
  still sees a write toggle's state when its read is a read call they may run.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from spark.buttons import classes
from spark.buttons.clicks import Clicker
from spark.buttons.definition import ActionButton
from spark.buttons.store import StoredButton
from spark.database.scope import Role
from spark.tables import buttons as tb
from spark.tables.schema import LIMITS
from spark.tables.snapshot import coerce_rows
from spark.tables.validate import TableRefused, validate
from tests.test_tables_buttons_definition import OPEN, TAG_ALL, TOGGLE

SCHEMAS: dict[str, dict[str, Any]] = {
    "get_document_tags": {
        "type": "object",
        "properties": {"document_id": {"type": "string"}},
        "required": ["document_id"],
    },
    "update_document_tags": {
        "type": "object",
        "properties": {
            "document_id": {"type": "string"},
            "document_ids": {"type": "array", "items": {"type": "string"}},
            "tags": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["tags"],
    },
    "get_document_binary": {
        "type": "object",
        "properties": {"document_id": {"type": "string"}},
        "required": ["document_id"],
    },
    "delete_document": {
        "type": "object",
        "properties": {"document_id": {"type": "string"}},
        "required": ["document_id"],
    },
}
TOOLS = {name: {"name": name, "inputSchema": schema} for name, schema in SCHEMAS.items()}
CLASSES = {
    "get_document_tags": "read",
    "update_document_tags": "write",
    "get_document_binary": "read",
}
POLICY = classes.policy(CLASSES, [])
PRIVILEGED = {**TOGGLE, "label": "Privileged", "list": {**TOGGLE["list"], "value": "privileged"}}
COLUMNS: list[dict[str, Any]] = [
    {"name": "Title", "type": "text"},
    {"name": "Tags", "type": "tags"},
    {"name": "Id", "type": "text", "hidden": True},
    {"name": "Code", "type": "buttons", "buttons": [OPEN, TOGGLE, PRIVILEGED]},
]


def definition(rows: list[list[Any]], **changes: Any) -> Any:
    return validate({"columns": COLUMNS, "rows": rows, **changes})


def planned(rows: list[list[Any]], tools: Any = None, **changes: Any) -> tb.Plan:
    spec = definition(rows, **changes)
    coerced, _, _ = coerce_rows(spec.columns, rows)
    return tb.plan(spec, coerced, TOOLS if tools is None else tools, POLICY)


def refusal(rows: list[list[Any]], tools: Any = None, **changes: Any) -> str:
    with pytest.raises(TableRefused) as caught:
        planned(rows, tools, **changes)
    return str(caught.value)


ROWS = [["Alpha", ["draft"], "doc-1", None], ["Beta", [], "doc-2", None]]


class TestPlan:
    def test_each_row_gets_its_own_buttons(self) -> None:
        made = planned(ROWS)
        assert len(made.buttons) == 6
        assert made.places == ((0, "c3"),) * 3 + ((1, "c3"),) * 3
        first, second = made.buttons[1], made.buttons[4]
        assert first.state is not None and second.state is not None
        assert first.state.arguments == {"document_id": "doc-1"}
        assert second.state.arguments == {"document_id": "doc-2"}
        assert second.on is not None and second.on.arguments == {"document_id": "doc-2"}
        assert made.buttons[3].call is not None
        assert made.buttons[3].call.arguments == {"document_id": "doc-2"}
        assert "$column" not in json.dumps([b.to_json() for b in made.buttons])
        assert made.notes == ()

    def test_a_row_without_the_value_has_no_such_button(self) -> None:
        made = planned([*ROWS, ["Gamma", [], None, None]])
        assert len(made.buttons) == 6
        assert made.notes == (
            "Code: 3 buttons were left out because their row has no value for a column " "they use",
        )

    def test_the_filled_value_is_checked_against_the_schema(self) -> None:
        rows = [["Alpha", ["draft"], "doc-1", None]]
        columns = [*COLUMNS[:2], {"name": "Id", "type": "number", "hidden": True}, COLUMNS[3]]
        spec = validate({"columns": columns, "rows": [["Alpha", [], 7, None]]})
        coerced, _, _ = coerce_rows(spec.columns, [["Alpha", [], 7, None]])
        with pytest.raises(TableRefused) as caught:
            tb.plan(spec, coerced, TOOLS, POLICY)
        assert "Row 1, Code: Open PDF for get_document_binary: document_id must be string" in (
            str(caught.value)
        )
        assert planned(rows).buttons

    def test_the_buttons_validator_decides(self) -> None:
        without = {k: v for k, v in TOOLS.items() if k != "get_document_binary"}
        assert "Code: Button 1 call: the tool get_document_binary is not available" in refusal(
            ROWS, without
        )
        delete = {
            "kind": "action",
            "label": "Delete",
            "call": {"tool": "delete_document", "arguments": {"document_id": {"$column": "Id"}}},
        }
        columns = [*COLUMNS[:3], {**COLUMNS[3], "buttons": [delete]}]
        assert "destructive" in refusal(ROWS, columns=columns)
        unknown = {**OPEN, "call": {**OPEN["call"], "arguments": {"document_id": {"$column": "X"}}}}
        columns = [*COLUMNS[:3], {**COLUMNS[3], "buttons": [unknown]}]
        assert "the column X is unknown" in refusal(ROWS, columns=columns)
        itself = {
            **OPEN,
            "call": {**OPEN["call"], "arguments": {"document_id": {"$column": "Code"}}},
        }
        columns = [*COLUMNS[:3], {**COLUMNS[3], "buttons": [itself]}]
        assert "the column Code is unknown" in refusal(ROWS, columns=columns)

    def test_caps(self) -> None:
        many = [[f"T{n}", [], f"doc-{n}", None] for n in range(LIMITS.button_rows + 1)]
        assert f"at most {LIMITS.button_rows} rows" in refusal(many)
        assert planned(many[: LIMITS.button_rows]).buttons
        twelve = [{**OPEN, "label": f"Open {n}"} for n in range(12)]
        columns = [*COLUMNS[:3], {**COLUMNS[3], "buttons": twelve}]
        rows = [[f"T{n}", [], f"doc-{n}", None] for n in range(LIMITS.buttons_total // 12 + 1)]
        assert f"at most {LIMITS.buttons_total:,} buttons in all" in refusal(rows, columns=columns)

    def test_table_buttons(self) -> None:
        made = planned(ROWS, table_buttons=[TAG_ALL])
        assert made.table_buttons == (
            {
                "kind": "action",
                "label": "Tag as reviewed",
                "call": {
                    "tool": "update_document_tags",
                    "arguments": {"document_ids": {"$column": "Id"}, "tags": ["reviewed"]},
                },
                "targets": "document_ids",
                "scopes": ["selected", "view", "all"],
            },
        )
        literal = {**TAG_ALL, "call": {**TAG_ALL["call"], "arguments": {"document_ids": ["a"]}}}
        assert "targets names the argument whose value is" in refusal(
            ROWS, table_buttons=[{**literal, "call": {**literal["call"]}}]
        )
        two = {
            **TAG_ALL,
            "call": {
                "tool": "update_document_tags",
                "arguments": {"document_ids": {"$column": "Id"}, "tags": [{"$column": "Title"}]},
            },
        }
        assert "only the targets argument can take a column" in refusal(ROWS, table_buttons=[two])
        assert "not available" in refusal(
            [r[:3] for r in ROWS],
            {k: v for k, v in TOOLS.items() if k != "update_document_tags"},
            columns=COLUMNS[:3],
            table_buttons=[TAG_ALL],
        )

    def test_row_cells(self) -> None:
        made = planned([*ROWS, ["Gamma", [], None, None]])
        ids = [f"button{n:02d}AbCdEfGhIjKl" for n in range(len(made.buttons))]
        spec = definition([*ROWS, ["Gamma", [], None, None]])
        rows = tb.row_cells(
            [list(r) for r in [*ROWS, ["Gamma", [], None, None]]], spec.columns, made.places, ids
        )
        assert rows[0][3] == ids[:3] and rows[1][3] == ids[3:] and rows[2][3] == []
        assert rows[0][:3] == ("Alpha", ["draft"], "doc-1")


# -- Views and states -------------------------------------------------------------------


class Runner:
    """A runner over synthetic tags, counting the calls."""

    def __init__(self, tools: Any = None) -> None:
        self.tags = {"doc-1": ["draft", "relevant"], "doc-2": []}
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.available = TOOLS if tools is None else tools

    def tools(self, clicker: Clicker, conversation_id: int) -> Any:
        return self.available

    def run(
        self, clicker: Clicker, conversation_id: int, tool: str, arguments: dict[str, Any]
    ) -> tuple[str, bool]:
        self.calls.append((tool, arguments))
        if tool == "get_document_tags":
            return json.dumps({"tags": self.tags.get(arguments["document_id"], [])}), False
        return "nope", True

    def show(self, *args: Any) -> Any:
        raise AssertionError("not used")


def saved(made: tb.Plan) -> list[StoredButton]:
    return [
        StoredButton(f"button{n:02d}AbCdEfGhIjKl", "SetAbCdEfGhIjKlMnOp", 5, n, spec)
        for n, spec in enumerate(made.buttons)
    ]


def who(runner: Runner, role: Role, denied: set[str] | None = None) -> tb.Viewer:
    clicker = Clicker("user-cora-0002", None, role)
    return tb.Viewer(clicker, 5, runner.available, POLICY, denied or set())


@pytest.fixture(autouse=True)
def _fresh() -> None:
    tb.forget()


class TestViews:
    @pytest.mark.parametrize(
        ("role", "enabled"),
        [
            (Role.OWNER, [True, True, True]),
            (Role.CONTRIBUTOR, [True, True, True]),
            (Role.VIEWER, [True, False, False]),
        ],
    )
    def test_per_role_and_kind(self, role: Role, enabled: list[bool]) -> None:
        buttons = saved(planned(ROWS))[:3]
        views = [tb.button_view(b, who(Runner(), role)) for b in buttons]
        assert [v["kind"] for v in views] == ["open", "toggle", "toggle"]
        assert [v["class"] for v in views] == ["read", "write", "write"]
        assert [v["enabled"] for v in views] == enabled
        if role is Role.VIEWER:
            assert views[1]["reason"] == "Read-only members can use read buttons only."
        assert views[0]["detail"]["target"] == "doc-1"
        assert "arguments" not in json.dumps(views)

    def test_a_tool_the_viewer_lacks_or_denied(self) -> None:
        buttons = saved(planned(ROWS))[:2]
        lacking = Runner({k: v for k, v in TOOLS.items() if k != "get_document_binary"})
        assert tb.button_view(buttons[0], who(lacking, Role.CONTRIBUTOR))["reason"] == (
            "You do not have the get_document_binary tool."
        )
        denied = who(Runner(), Role.CONTRIBUTOR, {"update_document_tags"})
        assert "not be allowed" in tb.button_view(buttons[1], denied)["reason"]

    def test_table_button_view(self) -> None:
        spec = definition(ROWS, table_buttons=[TAG_ALL])
        coerced, _, _ = coerce_rows(spec.columns, ROWS)
        made = tb.plan(spec, coerced, TOOLS, POLICY)
        from spark.tables.artefact import new_table

        table = new_table(
            "T",
            "",
            spec.columns,
            coerced,
            {},
            buttons_set="S" * 20,
            table_buttons=made.table_buttons,
        )
        view = tb.table_button_view(table, 0, who(Runner(), Role.CONTRIBUTOR), 2, 2)
        assert view["enabled"] and view["class"] == "write"
        assert view["detail"] == {
            "tool": "update_document_tags",
            "target": "the Id of each row chosen",
            "change": 'tags: ["reviewed"]',
        }
        viewer = tb.table_button_view(table, 0, who(Runner(), Role.VIEWER), 2, 2)
        assert not viewer["enabled"] and "Read-only" in viewer["reason"]
        assert tb.target_values(table, 0, [1, 0, 1]) == ["doc-2", "doc-1"]


class TestStates:
    def test_one_read_per_row_for_the_rows_given_only(self) -> None:
        rows = [[f"T{n}", [], f"doc-{n}", None] for n in range(30)]
        buttons = saved(planned(rows))
        runner = Runner()
        page = buttons[: 3 * 10]
        got = asyncio.run(tb.read_states(runner, who(runner, Role.CONTRIBUTOR), page))
        assert len(runner.calls) == 10
        assert {args["document_id"] for _, args in runner.calls} == {f"doc-{n}" for n in range(10)}
        toggles = [b for b in page if b.spec.kind == "toggle"]
        assert set(got) == {b.id for b in toggles}

    def test_states_and_lists(self) -> None:
        buttons = saved(planned(ROWS))
        runner = Runner()
        got = asyncio.run(tb.read_states(runner, who(runner, Role.CONTRIBUTOR), buttons))
        assert got[buttons[1].id] == ("on", ["draft", "relevant"])
        assert got[buttons[2].id] == ("off", ["draft", "relevant"])
        assert got[buttons[4].id] == ("off", [])
        assert buttons[0].id not in got

    def test_kept_briefly_then_fresh(self) -> None:
        buttons = saved(planned(ROWS))[:3]
        runner = Runner()
        viewer = who(runner, Role.CONTRIBUTOR)
        now = [100.0]
        asyncio.run(tb.read_states(runner, viewer, buttons, clock=lambda: now[0]))
        asyncio.run(tb.read_states(runner, viewer, buttons, clock=lambda: now[0]))
        assert len(runner.calls) == 1
        runner.tags["doc-1"] = []
        got = asyncio.run(tb.read_states(runner, viewer, buttons, fresh=True, clock=lambda: now[0]))
        assert len(runner.calls) == 2 and got[buttons[1].id][0] == "off"
        now[0] += 16
        asyncio.run(tb.read_states(runner, viewer, buttons, clock=lambda: now[0]))
        assert len(runner.calls) == 3

    def test_a_viewer_sees_a_write_toggles_state(self) -> None:
        buttons = saved(planned(ROWS))[:3]
        runner = Runner()
        got = asyncio.run(tb.read_states(runner, who(runner, Role.VIEWER), buttons))
        assert got[buttons[1].id][0] == "on"
        hidden = asyncio.run(
            tb.read_states(runner, who(runner, Role.VIEWER, {"get_document_tags"}), buttons)
        )
        assert hidden == {}

    def test_a_failed_read_is_unknown(self) -> None:
        buttons = saved(planned(ROWS))[:3]
        runner = Runner()
        runner.tags = {}

        def failing(*args: Any) -> tuple[str, bool]:
            runner.calls.append(("get_document_tags", {}))
            return "down", True

        runner.run = failing  # type: ignore[method-assign]
        got = asyncio.run(tb.read_states(runner, who(runner, Role.CONTRIBUTOR), buttons))
        assert got[buttons[1].id] == ("unknown", None)


def test_template_is_an_action_button() -> None:
    assert all(isinstance(b, ActionButton) for b in planned(ROWS).buttons)
