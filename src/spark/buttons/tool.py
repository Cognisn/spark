"""add_buttons: the tool the model calls to put buttons under its reply (TB6, TB10).

The input is the button definition (:data:`spark.buttons.definition.INPUT_SCHEMA`).
SPARK checks every bound call against the tools the turn's sender has and the button
policy, keeps the set on the server (:func:`spark.buttons.store.create_set`) and
answers with a line the chat page draws the set from (:data:`SET_MARKER`), holding only
the set's id and conversation. The conversation manager runs the tool, for the turn's
sender, in the turn's conversation; anywhere else it refuses.
"""

from __future__ import annotations

import json
from typing import Any, Final

from spark.buttons.definition import INPUT_SCHEMA, MAX_BUTTONS, MAX_LABEL, MAX_OPTIONS
from spark.buttons.store import ButtonSet

__all__ = ["DEFINITION", "SET_MARKER", "TOOL_NAME", "parse_line", "result_text", "set_ids"]

TOOL_NAME: Final = "add_buttons"
#: Begins the line of the tool's result that carries a button set (JSON after it).
SET_MARKER: Final = "[spark-buttons]"

DEFINITION: Final[dict[str, Any]] = {
    "name": TOOL_NAME,
    "description": (
        "Put buttons under your reply. Action buttons run one exact tool call when the "
        "user clicks, with no model step: kind action (one call), toggle (an on call, an "
        "off call and a read call that shows the current state; or a list toggle for a "
        "write that replaces a whole list, such as a document's tags) and open (a read "
        "call whose result holds a document link, opened in the preview pane). Only read "
        "and write tools can be bound; destructive tools (delete, send, publish, share, "
        "run) never. Reply buttons (reply.options) send the chosen label back to you as "
        "the user's message, with the option id; mark multi_select to let the user pick "
        "several. Use reply buttons instead of asking the user to type one of a few "
        f"answers. At most {MAX_BUTTONS} action buttons and {MAX_OPTIONS} reply options; "
        f"labels at most {MAX_LABEL} characters. You learn of action clicks on the next "
        "turn. See get_tool_documentation('add_buttons')."
    ),
    "inputSchema": INPUT_SCHEMA,
}


def result_text(button_set: ButtonSet) -> str:
    """The tool's result: the set's line, then what the user sees."""
    data = {"set": button_set.id, "conversation_id": button_set.conversation_id}
    line = f"{SET_MARKER} {json.dumps(data, separators=(',', ':'))}"
    parts = []
    if button_set.buttons:
        labels = ", ".join(f'"{b.label}"' for b in button_set.buttons)
        parts.append(f"{len(button_set.buttons)} action buttons ({labels})")
    if button_set.reply is not None:
        options = ", ".join(f'"{o.label}" ({o.id})' for o in button_set.reply.options)
        many = " (several can be chosen)" if button_set.reply.multi_select else ""
        parts.append(f"reply buttons {options}{many}")
    return (
        f"{line}\nThe user sees {' and '.join(parts)} under your reply. An action button "
        "runs its saved call when clicked; you will be told about clicks on the next turn. "
        "A reply choice comes back as the user's message."
    )


def parse_line(text: str) -> dict[str, Any] | None:
    """The set reference a tool result carries (``set``, ``conversation_id``), or None."""
    for line in str(text or "").splitlines():
        if not line.startswith(SET_MARKER):
            continue
        try:
            data = json.loads(line[len(SET_MARKER) :].strip())
            return {"set": str(data["set"]), "conversation_id": int(data["conversation_id"])}
        except (ValueError, KeyError, TypeError):
            return None
    return None


def set_ids(results: list[dict[str, Any]]) -> list[str]:
    """The set ids carried by a turn's tool results (successful ones only)."""
    found: list[str] = []
    for result in results:
        if not isinstance(result, dict) or result.get("is_error"):
            continue
        content = result.get("content")
        text = content if isinstance(content, str) else ""
        if isinstance(content, list):
            text = "\n".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
        ref = parse_line(text)
        if ref is not None:
            found.append(ref["set"])
    return found
