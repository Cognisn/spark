"""Values coerced to a column's cell type, as the table's snapshot keeps them.

Whatever a value's source (a row the model wrote, a spreadsheet cell, a field of a tool
result), it becomes one of these, and nothing else:

========== ================================================================
text       one line of plain text, at most ``LIMITS.cell_text`` characters
number     a finite int or float
date       ``YYYY-MM-DD``
datetime   ``YYYY-MM-DDTHH:MM:SSZ`` (UTC; a value without an offset is UTC)
boolean    true or false
tags       a list of short one-line labels, without repeats
buttons    the ids of the row's saved buttons (made by SPARK, never by a source)
========== ================================================================

or empty (``None``; ``[]`` for tags). A value that cannot be read as its column's type
is left empty and counted, so the tool can tell the model which columns lost values.
Text is never interpreted: markup stays the characters it was and is drawn as text.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Final

from spark.tables.schema import LIMITS

__all__ = ["Coerced", "coerce", "one_line"]

_TRUE: Final = frozenset({"true", "yes", "y", "1"})
_FALSE: Final = frozenset({"false", "no", "n", "0"})
_NUMBER_NOISE: Final = re.compile(r"[,_\s   ]")
_NUMBER: Final = re.compile(r"[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?")
_TAG_SPLIT: Final = re.compile(r"[;,]")
_SAFE_INT: Final = 2**53
# A saved button's id, as spark.buttons.store makes them.
_BUTTON_ID: Final = re.compile(r"[A-Za-z0-9_-]{16,64}")


@dataclass(frozen=True)
class Coerced:
    """A cell, whether a value was there but unreadable (``lost``), and whether text
    was cut short or tags dropped (``cut``)."""

    value: Any
    lost: bool = False
    cut: bool = False


def one_line(value: str, limit: int) -> tuple[str, bool]:
    """``value`` as one line: control and format characters become spaces, white space
    collapses; cut to ``limit`` characters with an ellipsis. Returns (text, cut)."""
    spaced = "".join(
        " " if unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp") else ch for ch in value
    )
    text = " ".join(spaced.split())
    if len(text) > limit:
        return text[: limit - 1].rstrip() + "…", True
    return text, False


def _text(value: Any) -> Coerced:
    if isinstance(value, bool):
        raw = "yes" if value else "no"
    elif isinstance(value, (int, float)):
        raw = "" if isinstance(value, float) and not math.isfinite(value) else _number_text(value)
    elif isinstance(value, str):
        raw = value
    elif isinstance(value, list) and all(
        v is None or isinstance(v, (str, int, float, bool)) for v in value
    ):
        raw = ", ".join("" if v is None else str(v) for v in value)
    else:
        raw = json.dumps(value, ensure_ascii=False, default=str, separators=(", ", ": "))
    text, cut = one_line(raw, LIMITS.cell_text)
    return Coerced(text or None, cut=cut)


def _number_text(value: int | float) -> str:
    if isinstance(value, float) and value.is_integer() and abs(value) < _SAFE_INT:
        return str(int(value))
    return str(value)


def _number(value: Any) -> Coerced:
    if isinstance(value, bool):
        return Coerced(None, lost=True)
    if isinstance(value, int):
        return Coerced(value if abs(value) < _SAFE_INT else float(value))
    if isinstance(value, float):
        return Coerced(value) if math.isfinite(value) else Coerced(None, lost=True)
    if isinstance(value, str):
        text = _NUMBER_NOISE.sub("", value)
        if not text:
            return Coerced(None)
        if not _NUMBER.fullmatch(text):
            return Coerced(None, lost=True)
        number = float(text)
        if not math.isfinite(number):
            return Coerced(None, lost=True)
        if number.is_integer() and abs(number) < _SAFE_INT and not re.search(r"[.eE]", text):
            return Coerced(int(number))
        return Coerced(number)
    return Coerced(None, lost=True)


def _parse_moment(value: str) -> dt.datetime | dt.date | None:
    text = value.strip()
    if len(text) == 10:
        try:
            return dt.date.fromisoformat(text)
        except ValueError:
            return None
    try:
        return dt.datetime.fromisoformat(text)
    except ValueError:
        return None


def _date(value: Any) -> Coerced:
    if not isinstance(value, str):
        return Coerced(None, lost=True)
    parsed = _parse_moment(value)
    if parsed is None:
        return Coerced(None, lost=True)
    day = parsed.date() if isinstance(parsed, dt.datetime) else parsed
    return Coerced(day.isoformat())


def _datetime(value: Any) -> Coerced:
    if not isinstance(value, str):
        return Coerced(None, lost=True)
    parsed = _parse_moment(value)
    if parsed is None:
        return Coerced(None, lost=True)
    if not isinstance(parsed, dt.datetime):
        parsed = dt.datetime(parsed.year, parsed.month, parsed.day)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    moment = parsed.astimezone(dt.timezone.utc).replace(microsecond=0)
    return Coerced(moment.strftime("%Y-%m-%dT%H:%M:%SZ"))


def _boolean(value: Any) -> Coerced:
    if isinstance(value, bool):
        return Coerced(value)
    if isinstance(value, (int, float)) and value in (0, 1):
        return Coerced(bool(value))
    if isinstance(value, str):
        word = value.strip().lower()
        if word in _TRUE:
            return Coerced(True)
        if word in _FALSE:
            return Coerced(False)
    return Coerced(None, lost=True)


def _tags(value: Any) -> Coerced:
    if isinstance(value, str):
        items: list[Any] = _TAG_SPLIT.split(value)
    elif isinstance(value, list):
        items = value
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        items = [_number_text(value)]
    else:
        return Coerced([], lost=True)
    tags: list[str] = []
    seen: set[str] = set()
    cut = lost = False
    for item in items:
        if item is None:
            continue
        if isinstance(item, bool) or not isinstance(item, (str, int, float)):
            lost = True
            continue
        text, was_cut = one_line(
            _number_text(item) if not isinstance(item, str) else item, LIMITS.tag_text
        )
        if not text or text.casefold() in seen:
            continue
        if len(tags) >= LIMITS.tags_per_cell:
            cut = True
            break
        seen.add(text.casefold())
        tags.append(text)
        cut = cut or was_cut
    return Coerced(tags, lost=lost, cut=cut)


def _button_ids(value: Any) -> Coerced:
    if not isinstance(value, list) or not all(
        isinstance(i, str) and _BUTTON_ID.fullmatch(i) for i in value
    ):
        return Coerced([])
    return Coerced(list(value))


def coerce(kind: str, value: Any) -> Coerced:
    """``value`` as a cell of type ``kind`` (see the module's table)."""
    if kind == "buttons":
        return _button_ids(value)
    if kind == "tags":
        return Coerced([]) if value is None or value == "" else _tags(value)
    if value is None or (isinstance(value, str) and not value.strip()):
        return Coerced(None)
    if kind == "text":
        return _text(value)
    if kind == "number":
        return _number(value)
    if kind == "date":
        return _date(value)
    if kind == "datetime":
        return _datetime(value)
    if kind == "boolean":
        return _boolean(value)
    return Coerced(None)
