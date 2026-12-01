"""Sort, filter and paging on the server, over every row of a stored table (TB5).

The page asks for one page at a time (``GET /tables/api/<file id>/page``) with:

* ``page`` (from 1) and ``size`` (1 to ``LIMITS.page_size_max``; ``LIMITS.page_size`` by
  default);
* ``sort``, a shown column's key (``c0``, ``c1``...), and ``dir``, ``asc`` or ``desc``;
* ``filters``, a JSON object of a shown column's key to its filter, by cell type:

  ========== ======================================================================
  text       ``{"contains": text}`` (any case)
  number     ``{"min": n, "max": n}`` (either or both, inclusive)
  date       ``{"from": "YYYY-MM-DD", "to": "YYYY-MM-DD"}`` (inclusive)
  datetime   ``{"from": instant, "to": instant}`` (ISO 8601, inclusive; the page sends
             the viewer's local day as instants)
  boolean    ``{"is": true}`` or ``{"is": false}``
  tags       ``{"includes": tag}`` (any case, the whole tag)
  ========== ======================================================================

A filtered column leaves out its empty cells. Empty cells sort last in either direction
and ties keep the snapshot's order. Hidden columns and buttons columns can be neither
sorted nor filtered, and hidden values never reach the page. A buttons cell reaches
:func:`page_payload` as the row's button ids; the endpoint draws them as buttons. A query outside these rules is refused with a
:class:`ViewRefused` naming what is allowed.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from spark.tables.artefact import StoredTable
from spark.tables.cells import coerce
from spark.tables.schema import LIMITS
from spark.tables.validate import Column

__all__ = ["FILTERS", "Query", "ViewRefused", "matching", "page_payload", "parse_query"]

FILTERS: Final[dict[str, tuple[str, ...]]] = {
    "text": ("contains",),
    "number": ("min", "max"),
    "date": ("from", "to"),
    "datetime": ("from", "to"),
    "boolean": ("is",),
    "tags": ("includes",),
}
_FILTER_TEXT: Final = 200


class ViewRefused(ValueError):
    """The query cannot be answered; the message says what is allowed."""


@dataclass(frozen=True)
class Query:
    page: int = 1
    size: int = LIMITS.page_size
    sort: str | None = None
    descending: bool = False
    filters: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)

    def described(self) -> dict[str, Any]:
        return {
            "sort": (
                {"column": self.sort, "direction": "desc" if self.descending else "asc"}
                if self.sort
                else None
            ),
            "filters": {k: dict(v) for k, v in self.filters.items()},
        }


def _whole(value: str | None, name: str, low: int, high: int, default: int) -> int:
    if value is None or value == "":
        return default
    if not value.isdigit() or not low <= int(value) <= high:
        raise ViewRefused(f"{name} is a whole number from {low} to {high:,}.")
    return int(value)


def _shown(table: StoredTable, key: Any, what: str) -> Column:
    column = table.column(str(key)) if isinstance(key, str) else None
    if column is None or column.hidden:
        keys = ", ".join(c.key for c in table.visible)
        raise ViewRefused(f"{what}; the columns shown are: {keys}.")
    if column.type == "buttons":
        raise ViewRefused(
            f"{column.key} is a buttons column; a buttons column cannot be sorted " "or filtered."
        )
    return column


def _number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ViewRefused(f"{name} is a number.")
    return float(value)


def _filter(column: Column, raw: Any) -> dict[str, Any]:
    allowed = FILTERS[column.type]
    if not isinstance(raw, dict) or not raw or any(k not in allowed for k in raw):
        raise ViewRefused(f"a {column.type} column filters by: {', '.join(allowed)}.")
    out: dict[str, Any] = {}
    for op, value in raw.items():
        if op in ("contains", "includes"):
            if not isinstance(value, str):
                raise ViewRefused(f"{op} is text.")
            if len(value) > _FILTER_TEXT:
                raise ViewRefused(f"{op} is at most {_FILTER_TEXT} characters.")
            out[op] = value
        elif op in ("min", "max"):
            out[op] = _number(value, op)
        elif op == "is":
            if not isinstance(value, bool):
                raise ViewRefused("is is true or false.")
            out[op] = value
        else:
            kind = column.type
            got = coerce(kind, value) if isinstance(value, str) else None
            if got is None or got.value is None:
                raise ViewRefused(
                    f"{op} is a date (YYYY-MM-DD)."
                    if kind == "date"
                    else f"{op} is a date and time (ISO 8601)."
                )
            out[op] = got.value
    return out


def parse_query(table: StoredTable, params: Mapping[str, str]) -> Query:
    """The checked query; raises :class:`ViewRefused`."""
    page = _whole(params.get("page"), "page", 1, 1_000_000, 1)
    size = _whole(params.get("size"), "size", 1, LIMITS.page_size_max, LIMITS.page_size)
    sort = params.get("sort") or None
    if sort is not None:
        _shown(table, sort, "sort names a column shown")
    direction = params.get("dir") or "asc"
    if direction not in ("asc", "desc"):
        raise ViewRefused("dir is asc or desc.")
    filters: dict[str, dict[str, Any]] = {}
    raw = params.get("filters")
    if raw:
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = None
        if not isinstance(parsed, dict):
            raise ViewRefused("filters is a JSON object: {column key: filter}.")
        for key, item in parsed.items():
            column = _shown(table, key, f"{str(key)[:20]} is not a column shown")
            filters[column.key] = _filter(column, item)
    return Query(page, size, sort, direction == "desc", filters)


def _empty(value: Any) -> bool:
    return value is None or value == []


def _test(column: Column, rule: Mapping[str, Any]) -> Callable[[Any], bool]:
    def keep(value: Any) -> bool:
        if _empty(value):
            return False
        for op, want in rule.items():
            if op == "contains" and str(want).casefold() not in str(value).casefold():
                return False
            if op == "includes" and str(want).casefold() not in {str(t).casefold() for t in value}:
                return False
            if op == "is" and value is not want:
                return False
            if op in ("min", "from") and value < want:
                return False
            if op in ("max", "to") and value > want:
                return False
        return True

    return keep


def _key(column: Column) -> Callable[[Any], Any]:
    if column.type == "text":
        return lambda v: str(v).casefold()
    if column.type == "tags":
        return lambda v: ", ".join(str(t) for t in v).casefold()
    return lambda v: v


def matching(table: StoredTable, query: Query) -> list[int]:
    """The indices of the rows the query shows, in order (every page)."""
    indices = list(range(len(table.rows)))
    positions = {c.key: n for n, c in enumerate(table.columns)}
    for name, rule in query.filters.items():
        column = table.column(name)
        assert column is not None
        test, at = _test(column, rule), positions[name]
        indices = [i for i in indices if test(table.rows[i][at])]
    if query.sort is None:
        return indices
    column = table.column(query.sort)
    assert column is not None
    at, key = positions[column.key], _key(column)
    filled = [i for i in indices if not _empty(table.rows[i][at])]
    empty = [i for i in indices if _empty(table.rows[i][at])]
    # Python's sort is stable with reverse too: ties keep the snapshot's order.
    filled.sort(key=lambda i: key(table.rows[i][at]), reverse=query.descending)
    return filled + empty


def page_payload(table: StoredTable, query: Query) -> dict[str, Any]:
    """What the page draws: the shown columns and one page of rows, with the counts."""
    rows = matching(table, query)
    pages = max(1, math.ceil(len(rows) / query.size))
    page = min(query.page, pages)
    start = (page - 1) * query.size
    shown = [n for n, c in enumerate(table.columns) if not c.hidden]
    return {
        "title": table.title,
        "caption": table.caption,
        "columns": [
            {"key": c.key, "name": c.name, "type": c.type, "format": dict(c.format)}
            for c in table.visible
        ],
        "hidden_columns": len(table.columns) - len(shown),
        "total": len(table.rows),
        "matched": len(rows),
        "page": page,
        "size": query.size,
        "pages": pages,
        **query.described(),
        "rows": [
            {"row": i, "cells": [table.rows[i][n] for n in shown]}
            for i in rows[start : start + query.size]
        ],
    }
