"""Where a table's rows come from (spark.tables.snapshot and spark.tables.results), on
SQLite and PostgreSQL.

* Inline rows are coerced to their column types; the lost values are counted per column.
* A CSV or Excel file is read through spark.charts.data with the charts scoping: one of
  this conversation's files or one of the sender's own; another user's file elsewhere
  answers as a file that does not exist. Columns map to headings by name or ``fields``.
* An earlier tool result of this conversation is read from the stored messages, by tool
  use id or by tool name (its latest result), through closed field paths. Results of
  SPARK's own tools and untrusted-content blocks (with or without a security notice) are
  read; an error, a withheld result, a truncated result and content that is not JSON
  are refused with what to do instead. A result of another conversation, or one of a
  conversation the sender is not a member of, answers exactly as a result that does not
  exist; a member of a shared conversation reads its results.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from spark import files as files_pkg
from spark.database import conversation_members, conversations
from spark.database import messages as msg_db
from spark.database.scope import Role
from spark.mode import Mode
from spark.safety.untrusted import SourceCategory, wrap
from spark.tables.snapshot import fill
from spark.tables.validate import TableRefused, validate

ADA = "user-ada-0001"
CORA = "user-cora-0002"
SAM = "user-sam-0004"
TURN = "0123456789abcdef0123456789abcdef"


class _Settings:
    def __init__(self, values: dict[str, Any]) -> None:
        self.values = values

    def get(self, key: str, default: Any = None, **_: Any) -> Any:
        return self.values.get(key, default)


@pytest.fixture
def bridge(spark_db_settings: Any) -> Iterator[Any]:
    from spark.db.standalone import open_standalone

    handle = open_standalone(spark_db_settings, auto_migrate=False)
    try:
        yield handle.sync_db
    finally:
        handle.close()


@pytest.fixture
def area(tmp_path: Path) -> Iterator[None]:
    files_pkg.configure(
        _Settings({"files.root": str(tmp_path / "volume"), "files.quota_mb": 0}),
        data_dir=tmp_path,
        runtime_mode=Mode.PERSONAL,
    )
    try:
        yield
    finally:
        files_pkg.reset()


@pytest.fixture
def talk(bridge: Any, area: None) -> int:
    cid: int = bridge.call(conversations.create_conversation, "Talk", "stub/model", ADA)
    bridge.call(conversation_members.share, ADA, cid, CORA, Role.CONTRIBUTOR)
    return cid


DOCS = {
    "total": 3,
    "results": [
        {
            "id": "doc-1",
            "title": "Alpha report",
            "score": 0.91,
            "meta": {"date": "2026-11-01", "tags": ["a", "b"]},
        },
        {"id": "doc-2", "title": '<img src=x onerror="alert(1)">', "score": "0.5", "meta": {}},
        {"id": "doc-3", "title": "Gamma", "score": "high", "meta": {"date": "soon"}},
    ],
}
COLUMNS = [
    {"name": "Title", "type": "text"},
    {"name": "Score", "type": "number"},
    {"name": "Date", "type": "date"},
    {"name": "Tags", "type": "tags"},
    {"name": "Id", "type": "text", "hidden": True},
]
FIELDS = {"Title": "title", "Score": "score", "Date": "meta.date", "Tags": "meta.tags", "Id": "id"}


def store_result(
    bridge: Any,
    cid: int,
    user: str,
    use_id: str,
    tool: str,
    content: str,
    *,
    is_error: bool = False,
) -> None:
    """Keep a tool call and its result exactly as the conversation manager does."""
    calls = [{"type": "tool_use", "id": use_id, "name": tool, "input": {}}]
    bridge.call(msg_db.add_message, cid, "assistant", json.dumps(calls), 1, user)
    results = [
        {"type": "tool_result", "tool_use_id": use_id, "content": content, "is_error": is_error}
    ]
    bridge.call(msg_db.add_message, cid, "user", "[TOOL_RESULTS]" + json.dumps(results), 1, user)


def result_definition(**source: Any) -> Any:
    return validate({"columns": COLUMNS, "tool_result": {"items": "results", **source}})


def refusal(bridge: Any, user: str, cid: int | None, definition: Any) -> str:
    with pytest.raises(TableRefused) as caught:
        fill(bridge, user, cid, definition)
    return str(caught.value)


class TestInline:
    def test_coerced_and_counted(self, bridge: Any, talk: int) -> None:
        spec = validate(
            {
                "columns": [{"name": "N", "type": "number"}, {"name": "Yes", "type": "boolean"}],
                "rows": [[1, "yes"], ["x", "maybe"], ["3", None]],
            }
        )
        snap = fill(bridge, ADA, talk, spec)
        assert snap.rows == ((1, True), (None, None), (3, None))
        assert snap.lost == {"N": 1, "Yes": 1}
        assert snap.source == {"kind": "rows"}


class TestFile:
    def upload(self, bridge: Any, user: str, cid: int | None, data: bytes, name: str) -> int:
        area = files_pkg.file_area(bridge)
        return int(
            area.save(
                user, f"u/{name}", data, filename=name, mime_type="text/csv", conversation_id=cid
            )
        )

    def test_a_conversation_file_mapped_by_name_and_fields(self, bridge: Any, talk: int) -> None:
        fid = self.upload(bridge, CORA, talk, b"Name,Mark,Other\nAda,90,x\nCora,=1+1,y\n", "m.csv")
        spec = validate(
            {
                "columns": [{"name": "Name", "type": "text"}, {"name": "Score", "type": "number"}],
                "file": {"file_id": fid, "fields": {"Score": "Mark"}},
            }
        )
        snap = fill(bridge, ADA, talk, spec)
        assert snap.rows == (("Ada", 90), ("Cora", None))
        assert snap.lost == {"Score": 1}
        assert snap.source == {"kind": "file", "file_id": fid, "sheet": None}

    def test_a_missing_heading_names_the_headings(self, bridge: Any, talk: int) -> None:
        fid = self.upload(bridge, ADA, talk, b"Name,Mark\nAda,90\n", "m.csv")
        spec = validate({"columns": [{"name": "Grade", "type": "text"}], "file": {"file_id": fid}})
        assert "has no column Grade. Its columns are: Name, Mark" in refusal(
            bridge, ADA, talk, spec
        )

    def test_another_users_file_elsewhere_is_not_found(self, bridge: Any, talk: int) -> None:
        fid = self.upload(bridge, SAM, None, b"Name\nx\n", "s.csv")
        spec = validate({"columns": [{"name": "Name", "type": "text"}], "file": {"file_id": fid}})
        missing = validate(
            {"columns": [{"name": "Name", "type": "text"}], "file": {"file_id": fid + 999}}
        )
        assert refusal(bridge, ADA, talk, spec) == refusal(bridge, ADA, talk, missing).replace(
            str(fid + 999), str(fid)
        )


class TestToolResult:
    def test_by_id_with_paths(self, bridge: Any, talk: int) -> None:
        store_result(bridge, talk, ADA, "toolu_01", "kvasir_search", json.dumps(DOCS))
        snap = fill(bridge, ADA, talk, result_definition(tool_use_id="toolu_01", fields=FIELDS))
        assert snap.rows[0] == ("Alpha report", 0.91, "2026-11-01", ["a", "b"], "doc-1")
        assert snap.rows[1] == ('<img src=x onerror="alert(1)">', 0.5, None, [], "doc-2")
        assert snap.rows[2] == ("Gamma", None, None, [], "doc-3")
        assert snap.lost == {"Score": 1, "Date": 1}
        assert snap.source == {
            "kind": "tool_result",
            "tool_use_id": "toolu_01",
            "tool": "kvasir_search",
        }

    def test_by_id_takes_that_result_only(self, bridge: Any, talk: int) -> None:
        store_result(bridge, talk, ADA, "toolu_01", "kvasir_search", json.dumps(DOCS))
        newer = {"results": [{"id": "doc-9", "title": "Newest"}]}
        store_result(bridge, talk, ADA, "toolu_02", "kvasir_search", json.dumps(newer))
        snap = fill(bridge, ADA, talk, result_definition(tool_use_id="toolu_01", fields=FIELDS))
        assert [r[4] for r in snap.rows] == ["doc-1", "doc-2", "doc-3"]
        message = refusal(bridge, ADA, talk, result_definition(tool_use_id="toolu_03"))
        assert "No earlier tool result toolu_03 in this conversation" in message

    def test_by_tool_name_takes_the_latest(self, bridge: Any, talk: int) -> None:
        store_result(bridge, talk, ADA, "toolu_01", "kvasir_search", json.dumps(DOCS))
        newer = {"results": [{"id": "doc-9", "title": "Newest"}]}
        store_result(bridge, talk, ADA, "toolu_02", "kvasir_search", json.dumps(newer))
        store_result(bridge, talk, ADA, "toolu_03", "other_tool", json.dumps(DOCS))
        spec = validate(
            {
                "columns": [{"name": "title", "type": "text"}],
                "tool_result": {"tool": "kvasir_search", "items": "results"},
            }
        )
        assert fill(bridge, ADA, talk, spec).rows == (("Newest",),)

    def test_untrusted_block_with_and_without_a_notice(self, bridge: Any, talk: int) -> None:
        block = wrap(
            json.dumps(DOCS), turn_id=TURN, source=SourceCategory.MCP, tool_name="kvasir_search"
        )
        store_result(bridge, talk, ADA, "toolu_m", "kvasir_search", block)
        notice = "[Spark security notice] The result of `x` below matched ...\n\n" + block
        store_result(bridge, talk, ADA, "toolu_w", "kvasir_search", notice)
        for use_id in ("toolu_m", "toolu_w"):
            snap = fill(bridge, ADA, talk, result_definition(tool_use_id=use_id, fields=FIELDS))
            assert len(snap.rows) == 3 and snap.rows[0][4] == "doc-1"

    def test_a_list_result_with_no_items_path(self, bridge: Any, talk: int) -> None:
        store_result(bridge, talk, ADA, "toolu_l", "t", json.dumps(DOCS["results"]))
        spec = validate(
            {"columns": [{"name": "id", "type": "text"}], "tool_result": {"tool_use_id": "toolu_l"}}
        )
        assert fill(bridge, ADA, talk, spec).rows == (("doc-1",), ("doc-2",), ("doc-3",))

    @pytest.mark.parametrize(
        ("content", "is_error", "words"),
        [
            ("Tool execution error: boom", True, "was an error"),
            (
                "[Spark security notice] The result of `kvasir_search` (mcp) was withheld "
                "because it matched prompt injection patterns.",
                False,
                "was withheld by SPARK's security check",
            ),
            ('{"results": [{"id": 1}, {"id": 2\n... [truncated]', False, "was cut short"),
            ("Found three documents: a, b and c.", False, "is not JSON"),
        ],
    )
    def test_unreadable_results_are_refused(
        self, bridge: Any, talk: int, content: str, is_error: bool, words: str
    ) -> None:
        store_result(bridge, talk, ADA, "toolu_x", "kvasir_search", content, is_error=is_error)
        assert words in refusal(bridge, ADA, talk, result_definition(tool_use_id="toolu_x"))

    def test_truncated_says_what_to_do(self, bridge: Any, talk: int) -> None:
        store_result(bridge, talk, ADA, "toolu_t", "s", '{"a": [1, \n... [truncated]')
        message = refusal(bridge, ADA, talk, result_definition(tool_use_id="toolu_t"))
        assert "fewer items" in message and "rows inline" in message

    def test_paths_that_match_nothing_name_the_fields(self, bridge: Any, talk: int) -> None:
        store_result(bridge, talk, ADA, "toolu_01", "s", json.dumps(DOCS))
        message = refusal(
            bridge, ADA, talk, result_definition(tool_use_id="toolu_01", fields={"Title": "name"})
        )
        assert "The field path for Title (name), Score (Score)" in message
        assert "fields of the first item are: id, title, score, meta" in message

    def test_items_must_be_a_list(self, bridge: Any, talk: int) -> None:
        store_result(bridge, talk, ADA, "toolu_01", "s", json.dumps(DOCS))
        spec = validate(
            {"columns": COLUMNS[:1], "tool_result": {"tool_use_id": "toolu_01", "items": "total"}}
        )
        assert "items (total) is not a list" in refusal(bridge, ADA, talk, spec)
        root = validate({"columns": COLUMNS[:1], "tool_result": {"tool_use_id": "toolu_01"}})
        assert "Lists in it: results" in refusal(bridge, ADA, talk, root)

    def test_too_many_items(self, bridge: Any, talk: int) -> None:
        store_result(
            bridge, talk, ADA, "toolu_big", "s", json.dumps([{"a": i} for i in range(5001)])
        )
        spec = validate(
            {
                "columns": [{"name": "a", "type": "number"}],
                "tool_result": {"tool_use_id": "toolu_big"},
            }
        )
        message = refusal(bridge, ADA, talk, spec)
        assert "more than 5,000 items" in message and "Ask the tool for fewer" in message

    def test_another_conversation_answers_not_found(self, bridge: Any, talk: int) -> None:
        other: int = bridge.call(conversations.create_conversation, "Other", "stub/model", ADA)
        store_result(bridge, other, ADA, "toolu_o", "kvasir_search", json.dumps(DOCS))
        absent = refusal(bridge, ADA, talk, result_definition(tool_use_id="toolu_nope"))
        moved = refusal(bridge, ADA, talk, result_definition(tool_use_id="toolu_o"))
        assert moved == absent.replace("toolu_nope", "toolu_o")
        assert "No earlier tool result toolu_o in this conversation" in moved
        by_name = refusal(bridge, ADA, talk, result_definition(tool="kvasir_search"))
        assert "No earlier result of kvasir_search in this conversation" in by_name

    def test_another_users_conversation_answers_not_found(self, bridge: Any, talk: int) -> None:
        private: int = bridge.call(conversations.create_conversation, "Mine", "stub/model", ADA)
        store_result(bridge, private, ADA, "toolu_p", "kvasir_search", json.dumps(DOCS))
        message = refusal(bridge, SAM, private, result_definition(tool_use_id="toolu_p"))
        assert "No earlier tool result toolu_p in this conversation" in message

    def test_a_member_of_a_shared_conversation_reads_its_results(
        self, bridge: Any, talk: int
    ) -> None:
        store_result(bridge, talk, ADA, "toolu_s", "kvasir_search", json.dumps(DOCS))
        snap = fill(bridge, CORA, talk, result_definition(tool_use_id="toolu_s", fields=FIELDS))
        assert len(snap.rows) == 3

    def test_needs_a_conversation(self, bridge: Any, talk: int) -> None:
        assert "only in a conversation" in refusal(
            bridge, ADA, None, result_definition(tool_use_id="toolu_s")
        )


class TestButtonsColumns:
    """A buttons column is never filled from a source: its cells start empty and SPARK
    puts the row's saved buttons in them when the table is made."""

    BUTTONS = {
        "name": "Code",
        "type": "buttons",
        "buttons": [{"kind": "action", "label": "Go", "call": {"tool": "t", "arguments": {}}}],
    }

    def test_a_tool_result_leaves_the_buttons_cells_empty(self, bridge: Any, talk: int) -> None:
        store_result(bridge, talk, ADA, "toolu_07", "kvasir_search", json.dumps(DOCS))
        spec = validate(
            {
                "columns": [*COLUMNS, self.BUTTONS],
                "tool_result": {"tool_use_id": "toolu_07", "items": "results", "fields": FIELDS},
            }
        )
        snap = fill(bridge, ADA, talk, spec)
        assert [row[-1] for row in snap.rows] == [[], [], []]
        assert snap.rows[0][:5] == ("Alpha report", 0.91, "2026-11-01", ["a", "b"], "doc-1")

    def test_a_file_needs_no_heading_for_a_buttons_column(self, bridge: Any, talk: int) -> None:
        fid = TestFile().upload(bridge, ADA, talk, b"Name\nAda\nCora\n", "n.csv")
        spec = validate(
            {"columns": [{"name": "Name", "type": "text"}, self.BUTTONS], "file": {"file_id": fid}}
        )
        assert fill(bridge, ADA, talk, spec).rows == (("Ada", []), ("Cora", []))
