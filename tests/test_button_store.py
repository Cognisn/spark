"""The saved buttons in the repositories (TB6, TB8, TB10, TB12, TB13), on SQLite and
(marked postgres) PostgreSQL.

Ada owns a conversation shared with Cora (Contributor) and Vic (Read-only); Sam is a
stranger.

* A set is kept only for a sender who may send in the conversation, with its buttons
  under unguessable ids and their calls server side.
* A reply set takes one choice (several when multi-select), from someone who may send,
  and locks; a later message from a person locks it too.
* Clicks are logged and handed to the next turn's note once.
* A bulk confirmation is single use, bound to its button and user, and expires.
* An open button's document is kept per person and button.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from spark.buttons import classes, definition, store
from spark.buttons.store import ChoiceRefused
from spark.database import conversation_members, conversations, messages
from spark.database.scope import NotOwned, NotPermitted, Role
from spark.db import Database

ADA = "user-ada-example"
CORA = "user-cora-example"
VIC = "user-vic-example"
SAM = "user-sam-example"

TOOLS = {
    "web_search": {
        "name": "web_search",
        "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}},
    },
    "store_memory": {
        "name": "store_memory",
        "inputSchema": {
            "type": "object",
            "properties": {"items": {"type": "array"}, "content": {"type": "string"}},
        },
    },
}


def spec(reply: bool = True, multi: bool = False) -> definition.ButtonSetSpec:
    data: dict[str, object] = {
        "buttons": [
            {
                "kind": "action",
                "label": "Search",
                "call": {"tool": "web_search", "arguments": {"query": "q"}},
            },
            {
                "kind": "action",
                "label": "Remember all",
                "call": {"tool": "store_memory", "arguments": {"items": [1, 2], "content": "c"}},
                "targets": "items",
            },
        ]
    }
    if reply:
        data["reply"] = {
            "options": [{"id": "yes", "label": "Yes"}, {"id": "no", "label": "No"}],
            "multi_select": multi,
        }
    return definition.validate(data, TOOLS, classes.policy({}, []))


async def shared(db: Database) -> int:
    cid = await conversations.create_conversation(db, "Talk", "model-a", ADA)
    await conversation_members.share(db, ADA, cid, CORA, Role.CONTRIBUTOR)
    await conversation_members.share(db, ADA, cid, VIC, Role.VIEWER)
    await messages.add_message(db, cid, "user", "Find things", 1, ADA)
    return cid


async def test_a_set_is_kept_with_its_buttons(spark_db: Database) -> None:
    cid = await shared(spark_db)
    made = await store.create_set(spark_db, CORA, cid, spec())
    assert len(made.id) >= 32 and made.user_guid == CORA and made.conversation_id == cid
    assert [len(b.id) >= 32 for b in made.buttons] == [True, True]
    assert len({made.id, *(b.id for b in made.buttons)}) == 3
    got = await store.get_set(spark_db, made.id)
    assert got is not None and [b.label for b in got.buttons] == ["Search", "Remember all"]
    button = await store.get_button(spark_db, made.buttons[1].id)
    assert button is not None and button.set_id == made.id
    assert button.spec.call is not None and button.spec.call.arguments["items"] == [1, 2]
    assert button.spec.tool_class is classes.ToolClass.WRITE and button.spec.count == 2
    assert await store.get_button(spark_db, "nothing") is None
    assert await store.get_set(spark_db, "nothing") is None


async def test_only_someone_who_may_send_keeps_a_set(spark_db: Database) -> None:
    cid = await shared(spark_db)
    with pytest.raises(NotPermitted):
        await store.create_set(spark_db, VIC, cid, spec())
    with pytest.raises(NotOwned):
        await store.create_set(spark_db, SAM, cid, spec())
    assert not await spark_db.fetch_value("SELECT COUNT(*) FROM button_sets")


async def test_binding_the_message(spark_db: Database) -> None:
    cid = await shared(spark_db)
    made = await store.create_set(spark_db, ADA, cid, spec())
    mid = await messages.add_message(spark_db, cid, "user", "[TOOL_RESULTS][]", 1, ADA)
    await store.bind_message(spark_db, cid, [made.id, "other"], mid)
    got = await store.get_set(spark_db, made.id)
    assert got is not None and got.message_id == mid


async def test_a_reply_choice_locks_the_set(spark_db: Database) -> None:
    cid = await shared(spark_db)
    made = await store.create_set(spark_db, ADA, cid, spec())
    assert not await store.is_locked(spark_db, made)
    with pytest.raises(NotPermitted):
        await store.choose(spark_db, VIC, made.id, ["yes"])
    with pytest.raises(NotOwned):
        await store.choose(spark_db, SAM, made.id, ["yes"])
    with pytest.raises(ChoiceRefused, match="one option"):
        await store.choose(spark_db, CORA, made.id, ["yes", "no"])
    with pytest.raises(ChoiceRefused, match="option"):
        await store.choose(spark_db, CORA, made.id, ["maybe"])
    with pytest.raises(ChoiceRefused):
        await store.choose(spark_db, CORA, made.id, [])
    chosen = await store.choose(spark_db, CORA, made.id, ["no"])
    assert chosen.chosen == ("no",) and chosen.chosen_by == CORA
    assert await store.is_locked(spark_db, chosen)
    with pytest.raises(ChoiceRefused, match="already"):
        await store.choose(spark_db, ADA, made.id, ["yes"])
    clicks = await store.take_clicks(spark_db, cid, 999)
    assert [(c.kind, c.user_guid, c.summary["options"]) for c in clicks] == [
        ("reply", CORA, [{"id": "no", "label": "No"}])
    ]


async def test_multi_select(spark_db: Database) -> None:
    cid = await shared(spark_db)
    made = await store.create_set(spark_db, ADA, cid, spec(multi=True))
    chosen = await store.choose(spark_db, ADA, made.id, ["no", "yes", "no"])
    assert chosen.chosen == ("no", "yes")


async def test_a_set_without_a_reply_cannot_be_chosen(spark_db: Database) -> None:
    cid = await shared(spark_db)
    made = await store.create_set(spark_db, ADA, cid, spec(reply=False))
    with pytest.raises(ChoiceRefused):
        await store.choose(spark_db, ADA, made.id, ["yes"])


async def test_the_conversation_moving_on_locks_older_sets(spark_db: Database) -> None:
    cid = await shared(spark_db)
    made = await store.create_set(spark_db, ADA, cid, spec())
    # The turn's own tool results and reply do not move it on.
    await messages.add_message(spark_db, cid, "user", "[TOOL_RESULTS][]", 1, ADA)
    await messages.add_message(spark_db, cid, "assistant", "Pick one.", 1, ADA)
    assert not await store.is_locked(spark_db, made)
    await messages.add_message(spark_db, cid, "user", "Something else", 1, CORA)
    assert await store.is_locked(spark_db, made)
    with pytest.raises(ChoiceRefused, match="moved on"):
        await store.choose(spark_db, ADA, made.id, ["yes"])


async def test_clicks_are_noted_once(spark_db: Database) -> None:
    cid = await shared(spark_db)
    made = await store.create_set(spark_db, ADA, cid, spec())
    button = made.buttons[0]
    for who in (ADA, VIC):
        await store.record_click(
            spark_db,
            conversation_id=cid,
            user_guid=who,
            button_id=button.id,
            set_id=made.id,
            kind="action",
            tool="web_search",
            outcome="done",
            summary={"label": "Search"},
        )
    first = await store.take_clicks(spark_db, cid, 10)
    assert [c.user_guid for c in first] == [ADA, VIC]
    assert await store.take_clicks(spark_db, cid, 11) == []
    other = await conversations.create_conversation(spark_db, "Other", "model-a", ADA)
    assert await store.take_clicks(spark_db, other, 12) == []


async def test_a_bulk_confirmation(spark_db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    cid = await shared(spark_db)
    made = await store.create_set(spark_db, ADA, cid, spec())
    bulk = made.buttons[1]
    token = await store.create_confirmation(spark_db, bulk, CORA, 2)
    assert len(token) >= 32
    # Bound to its button and user.
    assert not await store.use_confirmation(spark_db, token, made.buttons[0].id, CORA)
    assert not await store.use_confirmation(spark_db, token, bulk.id, ADA)
    assert not await store.use_confirmation(spark_db, "forged", bulk.id, CORA)
    # Single use.
    assert await store.use_confirmation(spark_db, token, bulk.id, CORA)
    assert not await store.use_confirmation(spark_db, token, bulk.id, CORA)
    # Expires.
    later = await store.create_confirmation(spark_db, bulk, CORA, 2)
    start = store.now()
    monkeypatch.setattr(
        store, "now", lambda: start + store.CONFIRMATION_LIFETIME + timedelta(seconds=1)
    )
    assert not await store.use_confirmation(spark_db, later, bulk.id, CORA)


async def test_a_kept_document(spark_db: Database) -> None:
    cid = await shared(spark_db)
    made = await store.create_set(spark_db, ADA, cid, spec())
    button = made.buttons[0].id
    assert await store.kept_document(spark_db, button, CORA) is None
    await store.keep_document(
        spark_db, button, CORA, cid, "https://k.example.com/a", 5, {"file_id": 5}
    )
    await store.keep_document(
        spark_db, button, CORA, cid, "https://k.example.com/b", 6, {"file_id": 6}
    )
    kept = await store.kept_document(spark_db, button, CORA)
    assert kept is not None and (kept.link, kept.file_id, kept.card) == (
        "https://k.example.com/b",
        6,
        {"file_id": 6},
    )
    assert await store.kept_document(spark_db, button, VIC) is None


async def test_a_deleted_conversation_takes_everything(spark_db: Database) -> None:
    cid = await conversations.create_conversation(spark_db, "Alone", "model-a", ADA)
    made = await store.create_set(spark_db, ADA, cid, spec())
    await store.create_confirmation(spark_db, made.buttons[1], ADA, 2)
    await store.record_click(
        spark_db,
        conversation_id=cid,
        user_guid=ADA,
        button_id=made.buttons[0].id,
        set_id=made.id,
        kind="action",
        tool="web_search",
        outcome="done",
        summary={},
    )
    await spark_db.execute("DELETE FROM conversations WHERE id = ?", (cid,))
    for table in ("button_sets", "buttons", "button_clicks", "button_confirmations"):
        assert not await spark_db.fetch_value(f"SELECT COUNT(*) FROM {table}"), table
