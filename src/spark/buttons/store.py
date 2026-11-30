"""The saved buttons: sets, buttons, clicks, bulk confirmations and kept documents.

Every function is an async repository taking an :class:`~spark.db.engine.Executor`
first. A set is kept only for a sender who may send in the conversation
(:func:`create_set`); reading a set or a button by its unguessable id is unscoped, and
every caller decides access through the conversation's access decision first, as the
project cards do. A reply choice (:func:`choose`) is made in one transaction with the
chooser's right to send, and takes the set only while nobody has chosen and the
conversation has not moved on.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Final

from spark.buttons.definition import (
    ActionButton,
    ButtonSetSpec,
    ReplyOption,
    ReplySpec,
    button_from_json,
)
from spark.database.scope import Capability, require_access
from spark.db.engine import Executor, Row

__all__ = [
    "CONFIRMATION_LIFETIME",
    "ButtonSet",
    "ChoiceRefused",
    "Click",
    "KeptDocument",
    "StoredButton",
    "bind_message",
    "choose",
    "create_confirmation",
    "create_set",
    "get_button",
    "get_set",
    "is_locked",
    "keep_document",
    "kept_document",
    "now",
    "record_click",
    "take_clicks",
    "use_confirmation",
]

#: How long a bulk write's confirmation can be used.
CONFIRMATION_LIFETIME: Final = timedelta(minutes=5)

_TOOL_RESULTS: Final = "[TOOL_RESULTS]"
# Messages SPARK writes in a person's place: they never move the conversation on.
_SPARK_MARKERS: Final = ("[TURN CANCELLED", "[COMPACTED CONTEXT", "[EMERGENCY TRUNCATION")


class ChoiceRefused(ValueError):
    """A reply choice that cannot be made; the message says why."""


def now() -> datetime:
    """The time confirmations are judged by (UTC)."""
    return datetime.now(timezone.utc)


def _stamp(at: datetime) -> str:
    return at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _token() -> str:
    return secrets.token_urlsafe(24)


@dataclass(frozen=True, slots=True)
class StoredButton:
    """An action button as kept: its id, set, conversation and the checked definition."""

    id: str
    set_id: str
    conversation_id: int
    position: int
    spec: ActionButton

    @property
    def label(self) -> str:
        return self.spec.label


@dataclass(frozen=True, slots=True)
class ButtonSet:
    """One add_buttons call as kept."""

    id: str
    conversation_id: int
    user_guid: str
    message_id: int | None
    after_message_id: int
    reply: ReplySpec | None
    chosen: tuple[str, ...] | None
    chosen_by: str | None
    chosen_at: str | None
    created_at: str
    buttons: tuple[StoredButton, ...]

    def option(self, option_id: str) -> ReplyOption | None:
        if self.reply is None:
            return None
        return next((o for o in self.reply.options if o.id == option_id), None)


@dataclass(frozen=True, slots=True)
class Click:
    """A logged click or reply choice."""

    id: int
    conversation_id: int
    button_id: str | None
    set_id: str | None
    user_guid: str
    kind: str
    tool: str | None
    outcome: str
    summary: dict[str, Any]
    created_at: str


@dataclass(frozen=True, slots=True)
class KeptDocument:
    link: str
    file_id: int
    card: dict[str, Any]


def _reply(text: Any) -> ReplySpec | None:
    if text is None:
        return None
    data = json.loads(str(text))
    return ReplySpec(
        tuple(ReplyOption(str(o["id"]), str(o["label"])) for o in data["options"]),
        bool(data.get("multi_select", False)),
    )


def _button(row: Row) -> StoredButton:
    return StoredButton(
        id=str(row["id"]),
        set_id=str(row["set_id"]),
        conversation_id=int(row["conversation_id"]),
        position=int(row["position"]),
        spec=button_from_json(json.loads(str(row["spec"]))),
    )


async def _buttons(db: Executor, set_id: str) -> tuple[StoredButton, ...]:
    rows = await db.fetch_all("SELECT * FROM buttons WHERE set_id = ? ORDER BY position", (set_id,))
    return tuple(_button(r) for r in rows)


async def _set(db: Executor, row: Row) -> ButtonSet:
    chosen = row["chosen"]
    return ButtonSet(
        id=str(row["id"]),
        conversation_id=int(row["conversation_id"]),
        user_guid=str(row["user_guid"]),
        message_id=None if row["message_id"] is None else int(row["message_id"]),
        after_message_id=int(row["after_message_id"]),
        reply=_reply(row["reply"]),
        chosen=None if chosen is None else tuple(json.loads(str(chosen))),
        chosen_by=None if row["chosen_by"] is None else str(row["chosen_by"]),
        chosen_at=None if row["chosen_at"] is None else str(row["chosen_at"]),
        created_at=str(row["created_at"]),
        buttons=await _buttons(db, str(row["id"])),
    )


async def create_set(
    db: Executor, user_guid: str, conversation_id: int, spec: ButtonSetSpec
) -> ButtonSet:
    """Keep a checked set for the turn's sender, who must be able to send in the
    conversation (:class:`~spark.database.scope.NotOwned` or
    :class:`~spark.database.scope.NotPermitted` otherwise)."""
    created = _stamp(now())
    set_id = _token()
    async with db.transaction() as conn:
        await require_access(conn, user_guid, conversation_id, Capability.CONTRIBUTE)
        newest = await conn.fetch_value(
            "SELECT MAX(id) FROM messages WHERE conversation_id = ?", (conversation_id,)
        )
        await conn.execute(
            """INSERT INTO button_sets
                (id, conversation_id, user_guid, after_message_id, reply, created_at)
                VALUES (?, ?, ?, ?, ?, ?)""",
            (
                set_id,
                conversation_id,
                user_guid,
                int(newest or 0),
                None if spec.reply is None else json.dumps(spec.reply.to_json()),
                created,
            ),
        )
        for position, button in enumerate(spec.buttons):
            await conn.execute(
                """INSERT INTO buttons
                    (id, set_id, conversation_id, position, kind, label, tool, tool_class,
                     spec, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    _token(),
                    set_id,
                    conversation_id,
                    position,
                    button.kind,
                    button.label,
                    button.tool,
                    button.tool_class.value,
                    json.dumps(button.to_json()),
                    created,
                ),
            )
        row = await conn.fetch_one("SELECT * FROM button_sets WHERE id = ?", (set_id,))
        assert row is not None
        return await _set(conn, row)


async def bind_message(
    db: Executor, conversation_id: int, set_ids: Iterable[str], message_id: int
) -> None:
    """Record the message that carries these sets (the turn's stored tool results)."""
    for set_id in set_ids:
        await db.execute(
            """UPDATE button_sets SET message_id = ?
                WHERE id = ? AND conversation_id = ? AND message_id IS NULL""",
            (message_id, set_id, conversation_id),
        )


async def get_set(db: Executor, set_id: str) -> ButtonSet | None:
    """A set by id, whoever's (unscoped: callers decide access to its conversation)."""
    row = await db.fetch_one("SELECT * FROM button_sets WHERE id = ?", (set_id,))
    return None if row is None else await _set(db, row)


async def get_button(db: Executor, button_id: str) -> StoredButton | None:
    """A button by id, whoever's (unscoped: callers decide access to its conversation)."""
    row = await db.fetch_one("SELECT * FROM buttons WHERE id = ?", (button_id,))
    return None if row is None else _button(row)


async def _moved_on(db: Executor, button_set: ButtonSet) -> bool:
    rows = await db.fetch_all(
        """SELECT content FROM messages
            WHERE conversation_id = ? AND role = 'user' AND id > ?
            ORDER BY id""",
        (button_set.conversation_id, button_set.after_message_id),
    )
    for row in rows:
        content = str(row["content"] or "")
        if not content.startswith(_TOOL_RESULTS) and not content.startswith(_SPARK_MARKERS):
            return True
    return False


async def is_locked(db: Executor, button_set: ButtonSet) -> bool:
    """Whether the set's reply buttons are locked: chosen, or the conversation has had a
    person's message since the set was made."""
    return button_set.chosen is not None or await _moved_on(db, button_set)


async def choose(db: Executor, user_guid: str, set_id: str, option_ids: Sequence[str]) -> ButtonSet:
    """Take the set's reply choice for ``user_guid``, who must be able to send in its
    conversation, and log it. Raises :class:`ChoiceRefused` for a choice the set does
    not allow or a set that is locked, and the access decision's refusals."""
    async with db.transaction() as conn:
        row = await conn.fetch_one("SELECT * FROM button_sets WHERE id = ?", (set_id,))
        if row is None:
            raise ChoiceRefused("These reply buttons are gone.")
        button_set = await _set(conn, row)
        await require_access(conn, user_guid, button_set.conversation_id, Capability.CONTRIBUTE)
        reply = button_set.reply
        if reply is None:
            raise ChoiceRefused("This set has no reply buttons.")
        picked = list(dict.fromkeys(str(o) for o in option_ids))
        if not picked:
            raise ChoiceRefused("Choose an option.")
        if len(picked) > 1 and not reply.multi_select:
            raise ChoiceRefused("Choose one option.")
        options = [button_set.option(o) for o in picked]
        if any(o is None for o in options):
            raise ChoiceRefused("That option is not in this set.")
        if button_set.chosen is not None:
            raise ChoiceRefused("An option has already been chosen.")
        if await _moved_on(conn, button_set):
            raise ChoiceRefused("The conversation has moved on; these buttons are locked.")
        stamp = _stamp(now())
        taken = await conn.execute(
            """UPDATE button_sets SET chosen = ?, chosen_by = ?, chosen_at = ?
                WHERE id = ? AND chosen IS NULL""",
            (json.dumps(picked), user_guid, stamp, set_id),
        )
        if not taken:
            raise ChoiceRefused("An option has already been chosen.")
        await _insert_click(
            conn,
            conversation_id=button_set.conversation_id,
            user_guid=user_guid,
            button_id=None,
            set_id=set_id,
            kind="reply",
            tool=None,
            outcome="done",
            summary={"options": [{"id": o.id, "label": o.label} for o in options if o]},
        )
        fresh = await conn.fetch_one("SELECT * FROM button_sets WHERE id = ?", (set_id,))
        assert fresh is not None
        return await _set(conn, fresh)


async def _insert_click(
    db: Executor,
    *,
    conversation_id: int,
    user_guid: str,
    button_id: str | None,
    set_id: str | None,
    kind: str,
    tool: str | None,
    outcome: str,
    summary: Mapping[str, Any],
) -> None:
    await db.execute(
        """INSERT INTO button_clicks
            (conversation_id, button_id, set_id, user_guid, kind, tool, outcome, summary,
             created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            conversation_id,
            button_id,
            set_id,
            user_guid,
            kind,
            tool,
            outcome,
            json.dumps(dict(summary)),
            _stamp(now()),
        ),
    )


async def record_click(
    db: Executor,
    *,
    conversation_id: int,
    user_guid: str,
    button_id: str | None,
    set_id: str | None,
    kind: str,
    tool: str | None,
    outcome: str,
    summary: Mapping[str, Any],
) -> None:
    """Log a click: who, which button, the tool, the outcome and what it did."""
    await _insert_click(
        db,
        conversation_id=conversation_id,
        user_guid=user_guid,
        button_id=button_id,
        set_id=set_id,
        kind=kind,
        tool=tool,
        outcome=outcome,
        summary=summary,
    )


def _click(row: Row) -> Click:
    return Click(
        id=int(row["id"]),
        conversation_id=int(row["conversation_id"]),
        button_id=None if row["button_id"] is None else str(row["button_id"]),
        set_id=None if row["set_id"] is None else str(row["set_id"]),
        user_guid=str(row["user_guid"]),
        kind=str(row["kind"]),
        tool=None if row["tool"] is None else str(row["tool"]),
        outcome=str(row["outcome"]),
        summary=dict(json.loads(str(row["summary"]))),
        created_at=str(row["created_at"]),
    )


async def take_clicks(db: Executor, conversation_id: int, message_id: int) -> list[Click]:
    """The conversation's clicks not yet noted to the model, oldest first, now noted
    against ``message_id`` (the user message whose turn carries the note, TB13)."""
    async with db.transaction() as conn:
        rows = await conn.fetch_all(
            """SELECT * FROM button_clicks
                WHERE conversation_id = ? AND noted_message_id IS NULL ORDER BY id""",
            (conversation_id,),
        )
        if rows:
            await conn.execute(
                """UPDATE button_clicks SET noted_message_id = ?
                    WHERE conversation_id = ? AND noted_message_id IS NULL AND id <= ?""",
                (message_id, conversation_id, int(rows[-1]["id"])),
            )
        return [_click(r) for r in rows]


async def create_confirmation(
    db: Executor, button: StoredButton, user_guid: str, count: int
) -> str:
    """A pending confirmation of a bulk write, for ``user_guid`` on ``button`` only."""
    token = _token()
    created = now()
    await db.execute(
        """INSERT INTO button_confirmations
            (id, button_id, conversation_id, user_guid, count, created_at, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            token,
            button.id,
            button.conversation_id,
            user_guid,
            count,
            _stamp(created),
            _stamp(created + CONFIRMATION_LIFETIME),
        ),
    )
    return token


async def use_confirmation(db: Executor, token: str, button_id: str, user_guid: str) -> bool:
    """Use a confirmation once: True only for its own button and user, unused and not
    expired."""
    used = await db.execute(
        """UPDATE button_confirmations SET used_at = ?
            WHERE id = ? AND button_id = ? AND user_guid = ? AND used_at IS NULL
            AND expires_at > ?""",
        (_stamp(now()), str(token), button_id, user_guid, _stamp(now())),
    )
    return bool(used)


async def kept_document(db: Executor, button_id: str, user_guid: str) -> KeptDocument | None:
    """The document an open button last fetched for ``user_guid``, or None."""
    row = await db.fetch_one(
        "SELECT link, file_id, card FROM button_documents WHERE button_id = ? AND user_guid = ?",
        (button_id, user_guid),
    )
    if row is None:
        return None
    return KeptDocument(str(row["link"]), int(row["file_id"]), dict(json.loads(str(row["card"]))))


async def keep_document(
    db: Executor,
    button_id: str,
    user_guid: str,
    conversation_id: int,
    link: str,
    file_id: int,
    card: Mapping[str, Any],
) -> None:
    """Remember the document an open button fetched for ``user_guid``."""
    async with db.transaction() as conn:
        await conn.execute(
            "DELETE FROM button_documents WHERE button_id = ? AND user_guid = ?",
            (button_id, user_guid),
        )
        await conn.execute(
            """INSERT INTO button_documents
                (button_id, user_guid, conversation_id, link, file_id, card, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                button_id,
                user_guid,
                conversation_id,
                link,
                file_id,
                json.dumps(dict(card)),
                _stamp(now()),
            ),
        )
