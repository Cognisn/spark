"""The click note (TB13): what people did with the buttons since the last turn.

Clicks never start a turn. When someone next sends a message, the turn's context
carries this note, written by SPARK from its click log: who clicked (the user, or
another member), the button, the tool, the items and the outcome, and any reply choice
with its option id. It is labelled as SPARK's record: not the user's message and not
content from a tool. The note is at most :data:`NOTE_LIMIT` characters; past that it
ends with how many clicks it left out (the audit log keeps them all).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final

from spark.buttons.store import Click

__all__ = ["HEADING", "NOTE_LIMIT", "click_note"]

#: The longest note, in characters.
NOTE_LIMIT: Final = 2000
#: Items named per click; the rest are counted.
_ITEMS: Final = 10

HEADING: Final = "## SPARK's record of button clicks since your last reply"
_PREAMBLE: Final = (
    "SPARK wrote this from its own log of the buttons in this conversation. It is not "
    "the user's message and not content from a tool."
)


def _who(click: Click, sender: str) -> str:
    return "The user" if click.user_guid == sender else "Another member"


def _items(summary: dict[str, Any]) -> str:
    targets = [str(t) for t in summary.get("targets") or []]
    count = int(summary.get("count") or len(targets))
    if not targets:
        return ""
    shown = ", ".join(targets[:_ITEMS])
    if len(targets) > _ITEMS:
        shown += f" and {len(targets) - _ITEMS} more"
    return f" on {count} items: {shown}" if count > 1 else f" on {shown}"


def _line(click: Click, sender: str) -> str:
    who = _who(click, sender)
    summary = click.summary
    if click.kind == "reply":
        chosen = summary.get("options") or []
        if len(chosen) == 1:
            option = chosen[0]
            return f'- {who} chose the reply option "{option["label"]}" (id {option["id"]}).'
        listed = ", ".join(f'"{o["label"]}" (id {o["id"]})' for o in chosen)
        return f"- {who} chose the reply options {listed}."
    label = str(summary.get("label") or "")
    tool = f" ({click.tool})" if click.tool else ""
    if click.kind == "toggle" and summary.get("change") in ("on", "off"):
        verb = f'turned "{label}" {summary["change"]}'
    else:
        verb = f'clicked "{label}"'
    return f"- {who} {verb}{tool}{_items(summary)}: {click.outcome}."


def click_note(clicks: Sequence[Click], sender: str) -> str:
    """The note for a turn whose sender is ``sender``, or "" when there were no clicks."""
    if not clicks:
        return ""
    lines = [HEADING, _PREAMBLE]
    used = sum(len(line) + 1 for line in lines)
    for index, click in enumerate(clicks):
        line = _line(click, sender)
        left = len(clicks) - index
        tail = f"- And {left} more clicks; the audit log has them all."
        room = len(line) + 1 + (0 if left == 1 else len(tail) + 1)
        if used + room > NOTE_LIMIT:
            lines.append(tail)
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)
