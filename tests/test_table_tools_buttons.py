"""create_table with buttons, through the tool registry, on SQLite and PostgreSQL.

* The sender's tools (the ``_button_tools`` callable the conversation manager gives the
  tool) decide which buttons can be bound; without them, or outside a conversation, a
  buttons column is refused with a reason and nothing is kept.
* A table with buttons keeps one button set in the conversation, one saved button per
  row and button with that row's values; the stored table holds the set id and each
  row's button ids, never a call; the result tells the model how many buttons each row
  has, and which rows had none.
* The sender must be able to send in the conversation; a refused definition keeps no
  set and no file.
"""

from __future__ import annotations

import json
from typing import Any

from spark.buttons import classes, store
from spark.database import files as files_db
from spark.preview.service import parse_card
from spark.tables import buttons as tb
from tests.test_table_tools import (  # noqa: F401 - fixtures
    ADA,
    CORA,
    SAM,
    bridge,
    config,
    conversation,
    run,
    settings,
    stored,
)
from tests.test_tables_buttons import CLASSES, PRIVILEGED, TOOLS
from tests.test_tables_buttons_definition import OPEN, TAG_ALL, TOGGLE

DOCS = {
    "columns": [
        {"name": "Title", "type": "text"},
        {"name": "Tags", "type": "tags"},
        {"name": "Id", "type": "text", "hidden": True},
        {
            "name": "Code",
            "type": "buttons",
            "buttons": [OPEN, TOGGLE, PRIVILEGED],
            "tags_column": "Tags",
        },
    ],
    "rows": [
        ["Alpha", ["draft"], "doc-1", None],
        ["Beta", [], "doc-2", None],
        ["Gamma", [], None, None],
    ],
    "table_buttons": [TAG_ALL],
}


def with_tools(cfg: dict[str, Any], tools: Any = None) -> dict[str, Any]:
    return {**cfg, tb.TOOLS_KEY: lambda: TOOLS if tools is None else tools}


def policy(monkeypatch: Any) -> None:
    values = {classes.CLASSES_SETTING: dict(CLASSES), classes.DISABLED_SETTING: []}
    monkeypatch.setattr(classes, "_setting", values.get)


def sets(bridge: Any, cid: int) -> list[Any]:
    rows = bridge.call(_set_rows, cid)
    return list(rows)


async def _set_rows(db: Any, cid: int) -> list[Any]:
    rows = await db.fetch_all("SELECT id FROM button_sets WHERE conversation_id = ?", (cid,))
    return [str(r["id"]) for r in rows]


class TestCreateWithButtons:
    def test_saved_per_row_and_kept_with_the_table(
        self, bridge: Any, conversation: int, monkeypatch: Any
    ) -> None:
        policy(monkeypatch)
        text, error = run(
            {"title": "Coding", "definition": DOCS}, with_tools(config(bridge, cid=conversation))
        )
        assert error is False, text
        assert "Each row has its own buttons (6 in all)" in text
        assert "1 table button (Tag as reviewed)" in text
        assert "Code: 3 buttons were left out" in text
        card = parse_card(text)
        assert card is not None
        _, table = stored(bridge, ADA, card.file_id)
        assert table.buttons_set is not None
        made = bridge.call(store.get_set, table.buttons_set)
        assert made is not None and made.conversation_id == conversation
        assert made.user_guid == ADA and len(made.buttons) == 6
        ids = [b.id for b in made.buttons]
        assert [r[3] for r in table.rows] == [ids[:3], ids[3:], []]
        assert made.buttons[4].spec.state is not None
        assert made.buttons[4].spec.state.arguments == {"document_id": "doc-2"}
        assert table.table_buttons[0]["targets"] == "document_ids"
        row = bridge.call(files_db.get_user_file, ADA, card.file_id)
        assert row is not None
        raw = json.dumps(table.columns[3].stored())
        assert "arguments" not in raw and "get_document" not in raw

    def test_the_senders_tools_decide(
        self, bridge: Any, conversation: int, monkeypatch: Any
    ) -> None:
        policy(monkeypatch)
        lacking = {k: v for k, v in TOOLS.items() if k != "get_document_binary"}
        text, error = run(
            {"title": "Coding", "definition": DOCS},
            with_tools(config(bridge, cid=conversation), lacking),
        )
        assert error is True
        assert "The table was not made: Code: Button 1 call: the tool get_document_binary" in text
        assert sets(bridge, conversation) == []
        assert bridge.call(files_db.list_user_files, ADA) == []

    def test_refused_without_tools_or_a_conversation(
        self, bridge: Any, conversation: int, monkeypatch: Any
    ) -> None:
        policy(monkeypatch)
        text, error = run({"title": "Coding", "definition": DOCS}, config(bridge, cid=conversation))
        assert error is True and "buttons are not available here" in text
        text, error = run({"title": "Coding", "definition": DOCS}, with_tools(config(bridge)))
        assert error is True and "Buttons in a table work only in a conversation" in text
        assert sets(bridge, conversation) == []

    def test_a_contributor_can_and_a_stranger_cannot(
        self, bridge: Any, conversation: int, monkeypatch: Any
    ) -> None:
        policy(monkeypatch)
        text, error = run(
            {"title": "Coding", "definition": DOCS},
            with_tools(config(bridge, CORA, conversation)),
        )
        assert error is False, text
        text, error = run(
            {"title": "Coding", "definition": DOCS},
            with_tools(config(bridge, SAM, conversation)),
        )
        assert error is True and "cannot send in this conversation" in text
        assert len(sets(bridge, conversation)) == 1

    def test_a_table_without_buttons_needs_no_tools(self, bridge: Any, conversation: int) -> None:
        plain = {
            "columns": DOCS["columns"][:3],
            "rows": [r[:3] for r in DOCS["rows"]],
        }
        text, error = run({"title": "Plain", "definition": plain}, config(bridge, cid=conversation))
        assert error is False, text
        assert "buttons" not in text.splitlines()[0]
        assert sets(bridge, conversation) == []
