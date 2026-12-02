"""What the page reported when it drew a stored diagram, until the model is told.

The chat page draws a diagram with Mermaid in the browser; the server never parses it.
When a card is drawn the page reports the outcome once per file per page load
(``POST /charts/api/<file id>/drawn``): drawn, or failed with Mermaid's message. The
latest outcome per file is kept here, in memory, per conversation (no table: it is
needed only until the next turn of the conversation, and a lost report costs at most
one context line). At the next turn the conversation manager takes the failures not yet
reported (:func:`take_failures`) and tells the model, once each.

* The error is data: control characters become spaces, runs of spaces one, and it is
  cut to :data:`ERROR_LIMIT` characters. The diagram's source is never kept.
* A failure already told to the model is not told again when a page reports it again
  (a reload); a new failure message for the file is.
* A diagram that draws clears the failures of the same title in the conversation made
  before it (a newer diagram with the same title supersedes them), and a failure
  reported for a diagram older than one of the same title that drew is ignored.

Kept per process: on a server with several replicas a report reaches the replica that
served it, and a restart forgets every outcome (the pages report again when they load).
"""

from __future__ import annotations

import re
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import Final

__all__ = [
    "ERROR_LIMIT",
    "Failure",
    "clean_error",
    "outcome",
    "record",
    "reset",
    "take_failures",
]

ERROR_LIMIT: Final = 300
# At most this many conversations, and diagrams in each, are kept (the oldest go first).
MAX_CONVERSATIONS: Final = 1000
MAX_FILES: Final = 100

_CONTROL: Final = re.compile(r"[\x00-\x1f\x7f-\x9f  ]+")
_SPACES: Final = re.compile(r"\s+")


@dataclass
class _Outcome:
    title: str
    drawn: bool
    error: str
    told: bool = False


@dataclass(frozen=True)
class Failure:
    """A diagram the page could not draw, for the model."""

    file_id: int
    title: str
    error: str


_lock = threading.Lock()
_outcomes: OrderedDict[int, OrderedDict[int, _Outcome]] = OrderedDict()


def clean_error(value: object) -> str:
    """Mermaid's message as one line of plain text, at most :data:`ERROR_LIMIT` long."""
    text = _CONTROL.sub(" ", str(value or ""))
    text = _SPACES.sub(" ", text).strip()
    if len(text) > ERROR_LIMIT:
        text = text[: ERROR_LIMIT - 3].rstrip() + "..."
    return text


def record(conversation_id: int, file_id: int, title: str, drawn: bool, error: str = "") -> None:
    """Keep the latest outcome of drawing diagram ``file_id`` of ``conversation_id``."""
    message = "" if drawn else (clean_error(error) or "Mermaid could not draw it")
    with _lock:
        files = _outcomes.get(conversation_id)
        if files is None:
            files = OrderedDict()
            _outcomes[conversation_id] = files
            while len(_outcomes) > MAX_CONVERSATIONS:
                _outcomes.popitem(last=False)
        else:
            _outcomes.move_to_end(conversation_id)
        if drawn:
            for other in [f for f, o in files.items() if o.title == title and f < file_id]:
                del files[other]
        elif any(o.drawn and o.title == title and f > file_id for f, o in files.items()):
            return  # a newer diagram of the same title drew: this one is superseded
        previous = files.get(file_id)
        told = (
            previous is not None
            and not previous.drawn
            and not drawn
            and previous.error == message
            and previous.told
        )
        files[file_id] = _Outcome(title, drawn, message, told)
        files.move_to_end(file_id)
        while len(files) > MAX_FILES:
            files.popitem(last=False)


def take_failures(conversation_id: int) -> list[Failure]:
    """The conversation's failures not yet told to the model, now marked as told."""
    with _lock:
        files = _outcomes.get(conversation_id)
        if not files:
            return []
        found = []
        for file_id, item in files.items():
            if not item.drawn and not item.told:
                item.told = True
                found.append(Failure(file_id, item.title, item.error))
        return found


def outcome(conversation_id: int, file_id: int) -> tuple[bool, str] | None:
    """The latest outcome kept for a diagram: (drawn, error), or None."""
    with _lock:
        files = _outcomes.get(conversation_id)
        item = files.get(file_id) if files is not None else None
        return None if item is None else (item.drawn, item.error)


def reset() -> None:
    """Forget every outcome (tests)."""
    with _lock:
        _outcomes.clear()
