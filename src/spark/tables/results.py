"""Rows from an earlier tool result of the conversation (TB3).

How tool results are kept: after each batch of tool calls the conversation manager
stores the assistant message (its content blocks, each ``tool_use`` with its id and
name) and then a ``user`` message holding ``[TOOL_RESULTS]`` and the JSON list of
``tool_result`` blocks ``{tool_use_id, content, is_error}``. ``content`` is exactly what
the model was given: SPARK's own tools' text as returned, and every external result
inside the turn's untrusted-content block (:func:`spark.safety.untrusted.wrap`), after a
security notice when it was flagged, or only the notice when it was withheld. Every
result was cut to the turn's ``max_tool_result_tokens`` before it was stored, with
``... [truncated]`` at its end.

:func:`load_items` reads those messages through
:func:`spark.database.messages.get_messages`, which returns only a conversation the
sender may read, so a result of another conversation, or of a conversation the sender
is not in, is simply not found. It takes the content out of its block, parses it as
JSON and follows the definition's ``items`` path to the list of items. The values are
untrusted (A16): they become cell data and nothing else.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Final

from spark.database import messages as msg_db
from spark.files.area import BridgeLike
from spark.tables.schema import LIMITS
from spark.tables.validate import Path, ResultSource, TableRefused, plain

__all__ = ["RESULTS_MARKER", "TRUNCATED", "FoundResult", "follow", "load_items", "unwrap"]

RESULTS_MARKER: Final = "[TOOL_RESULTS]"
TRUNCATED: Final = "\n... [truncated]"
_NOTICE: Final = "[Spark security notice]"
_OPEN: Final = re.compile(
    r'<untrusted-content id="([0-9a-f]{8,64})" source="[a-z]+" tool="[^"\n]*">\n'
)
_MISSING: Final = object()


@dataclass(frozen=True)
class FoundResult:
    tool_use_id: str
    tool: str | None
    items: list[Any]


def _blocks(content: Any) -> list[Any]:
    try:
        value = json.loads(content) if isinstance(content, str) else None
    except ValueError:
        return []
    return value if isinstance(value, list) else []


def _text(content: Any) -> str:
    """A result block's content as text (a string, or a list of text parts)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(p.get("text", ""))
            for p in content
            if isinstance(p, dict) and p.get("type") == "text"
        )
    return ""


def _find(
    db: BridgeLike, user: str, conversation_id: int, source: ResultSource
) -> tuple[str, str | None, dict[str, Any]] | None:
    """The newest matching (tool use id, tool name, result block), or None."""
    rows = db.call(msg_db.get_messages, user, conversation_id, include_rolled_up=True)
    names: dict[str, str] = {}
    results: list[dict[str, Any]] = []
    for row in rows:
        content = row["content"]
        if not isinstance(content, str):
            continue
        if row["role"] == "assistant":
            for block in _blocks(content):
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    names[str(block.get("id", ""))] = str(block.get("name", ""))
        elif row["role"] == "user" and content.startswith(RESULTS_MARKER):
            for block in _blocks(content[len(RESULTS_MARKER) :]):
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    results.append(block)
    for block in reversed(results):
        use_id = str(block.get("tool_use_id", ""))
        tool = names.get(use_id)
        if source.tool_use_id is not None and use_id == source.tool_use_id:
            return use_id, tool, block
        if source.tool is not None and tool == source.tool:
            return use_id, tool, block
    return None


def unwrap(text: str, what: str) -> str:
    """The content of a stored result: out of its untrusted-content block, if any."""
    body = text
    if body.startswith(_NOTICE):
        # A warning before the block, or a withheld result (only the notice).
        start = body.find("<untrusted-content ")
        if start < 0:
            raise TableRefused(
                f"{what} was withheld by SPARK's security check, so it cannot fill a table."
            )
        body = body[start:]
    opened = _OPEN.match(body)
    if opened is not None:
        closing = f'\n</untrusted-content id="{opened.group(1)}">'
        if not body.endswith(closing):
            raise TableRefused(f"{what} is not complete, so it cannot fill a table.")
        body = body[opened.end() : -len(closing)]
    return body


def follow(value: Any, path: Path) -> Any:
    """The value at ``path`` in ``value``, or a marker object when there is none."""
    current = value
    for part in path:
        if isinstance(current, dict):
            key = str(part)
            if key not in current:
                return _MISSING
            current = current[key]
        elif isinstance(current, list) and isinstance(part, int):
            if part >= len(current):
                return _MISSING
            current = current[part]
        else:
            return _MISSING
    return current


def missing(value: Any) -> bool:
    return value is _MISSING


def load_items(
    db: BridgeLike, user: str, conversation_id: int | None, source: ResultSource
) -> FoundResult:
    """The list of items the definition's result holds; raises :class:`TableRefused`."""
    if conversation_id is None:
        raise TableRefused("A table can be filled from a tool result only in a conversation.")
    found = _find(db, user, conversation_id, source)
    if found is None:
        if source.tool_use_id is not None:
            raise TableRefused(
                f"No earlier tool result {plain(source.tool_use_id, 128)} in this "
                "conversation. Name a result of an earlier step (a result of the same step "
                "as create_table is not kept yet)."
            )
        raise TableRefused(
            f"No earlier result of {plain(source.tool, 128)} in this conversation. Call it "
            "first, then create the table in a later step."
        )
    use_id, tool, block = found
    what = f"The result of {plain(tool or 'the tool', 128)} ({plain(use_id, 128)})"
    if block.get("is_error"):
        raise TableRefused(f"{what} was an error, so it cannot fill a table.")
    text = _text(block.get("content"))
    if text.endswith(TRUNCATED) or text.endswith("... [truncated]"):
        raise TableRefused(
            f"{what} was cut short before it was kept (it was longer than the tool result "
            "limit), so it cannot fill a table. Ask the tool for fewer items or a smaller "
            "page and make the table from that result, or give the rows inline."
        )
    body = unwrap(text, what)
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise TableRefused(
            f"{what} is not JSON, so SPARK cannot read fields from it. Give the rows inline."
        ) from exc
    items = follow(data, source.items)
    if not isinstance(items, list):
        where = ".".join(str(p) for p in source.items)
        if not source.items:
            lists = (
                [plain(k) for k, v in data.items() if isinstance(v, list)]
                if isinstance(data, dict)
                else []
            )
            raise TableRefused(
                f"{what} is not a list; name the list of items in tool_result.items. "
                f"Lists in it: {', '.join(lists) or 'none'}."
            )
        raise TableRefused(f"{what}: items ({plain(where)}) is not a list in the result.")
    if len(items) > LIMITS.rows:
        raise TableRefused(
            f"{what} has more than {LIMITS.rows:,} items; a table takes at most "
            f"{LIMITS.rows:,}. Ask the tool for fewer."
        )
    return FoundResult(use_id, tool, items)
