"""A table's rows, filled from its source and coerced, as they are kept (TB3).

:func:`fill` takes a checked definition and returns its :class:`Snapshot`: one tuple of
cells per row in column order, coerced to the column types (:mod:`spark.tables.cells`),
with the number of unreadable values per column, whether any text was cut, and where
the rows came from. The rows are read once, when the table is made, and kept with it;
the table never reads its source again.

* Inline rows are the definition's own.
* A file is read through :mod:`spark.charts.data`, scoped exactly as a chart's file:
  one of this conversation's files or one of the sender's own. A column takes the
  heading named in ``fields``, or its own name.
* A tool result is read from the conversation's stored messages
  (:mod:`spark.tables.results`); a column takes the path named in ``fields``, or the
  key of its own name.

A buttons column is never read from the source: its cells start empty, and SPARK puts
the row's saved button ids in them when the table is made (:mod:`spark.tables.buttons`).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from spark.charts.data import load_file_table
from spark.charts.validate import ChartRefused, FileData
from spark.files.area import BridgeLike
from spark.tables.cells import coerce
from spark.tables.results import follow, load_items, missing
from spark.tables.schema import LIMITS
from spark.tables.validate import (
    Column,
    Definition,
    FileSource,
    InlineRows,
    Path,
    TableRefused,
    plain,
)

__all__ = ["Snapshot", "fill", "coerce_rows"]


@dataclass(frozen=True)
class Snapshot:
    rows: tuple[tuple[Any, ...], ...]
    lost: dict[str, int] = field(default_factory=dict)
    cut: bool = False
    source: dict[str, Any] = field(default_factory=dict)


def coerce_rows(
    columns: Sequence[Column], rows: Sequence[Sequence[Any]]
) -> tuple[tuple[tuple[Any, ...], ...], dict[str, int], bool]:
    """``rows`` coerced to the column types: (rows, lost values per column, cut)."""
    lost: dict[str, int] = {}
    cut = False
    out: list[tuple[Any, ...]] = []
    for row in rows:
        cells: list[Any] = []
        for column, value in zip(columns, row, strict=True):
            got = coerce(column.type, value)
            if got.lost:
                lost[column.name] = lost.get(column.name, 0) + 1
            cut = cut or got.cut
            cells.append(got.value)
        out.append(tuple(cells))
    return tuple(out), lost, cut


def _file_rows(
    db: BridgeLike, user: str, conversation_id: int | None, spec: Definition, source: FileSource
) -> list[tuple[Any, ...]]:
    try:
        table = load_file_table(db, user, conversation_id, FileData(source.file_id, source.sheet))
    except ChartRefused as exc:
        raise TableRefused(str(exc).replace("to chart", "to show")) from exc
    headings = [
        None if c.type == "buttons" else source.fields.get(c.name, c.name) for c in spec.columns
    ]
    absent = [h for h in headings if h is not None and h not in table.columns]
    if absent:
        raise TableRefused(
            f"The file has no column {', '.join(plain(h) for h in absent)}. Its columns are: "
            f"{', '.join(table.columns)}. Map a column to a heading in file.fields."
        )
    keep = [None if h is None else table.columns.index(h) for h in headings]
    return [tuple(None if i is None else r[i] for i in keep) for r in table.rows]


def _first_fields(items: list[Any]) -> str:
    first = next((i for i in items if isinstance(i, dict)), None)
    return ", ".join(plain(k) for k in first) if first else "none (the items are not objects)"


def _result_rows(
    db: BridgeLike, user: str, conversation_id: int | None, spec: Definition
) -> tuple[list[tuple[Any, ...]], dict[str, Any]]:
    assert not isinstance(spec.source, (InlineRows, FileSource))
    source = spec.source
    found = load_items(db, user, conversation_id, source)
    paths: list[Path] = [source.fields.get(c.name, (c.name,)) for c in spec.columns]
    rows: list[tuple[Any, ...]] = []
    # A buttons column is never read from the result.
    matched = [c.type == "buttons" for c in spec.columns]
    for item in found.items:
        cells: list[Any] = []
        for index, path in enumerate(paths):
            if spec.columns[index].type == "buttons":
                cells.append(None)
                continue
            value = follow(item, path)
            if missing(value):
                value = None
            else:
                matched[index] = True
            cells.append(value)
        rows.append(tuple(cells))
    if found.items:
        unmatched = [
            f"{plain(c.name)} ({plain('.'.join(str(p) for p in path))})"
            for c, path, hit in zip(spec.columns, paths, matched, strict=True)
            if not hit
        ]
        if unmatched:
            raise TableRefused(
                f"The field path for {', '.join(unmatched)} matched nothing in any of the "
                f"{len(found.items)} items; the fields of the first item are: "
                f"{_first_fields(found.items)}. Map each column in tool_result.fields."
            )
    return rows, {"kind": "tool_result", "tool_use_id": found.tool_use_id, "tool": found.tool}


def fill(db: BridgeLike, user: str, conversation_id: int | None, spec: Definition) -> Snapshot:
    """The definition's rows, read and coerced for ``user``; raises :class:`TableRefused`."""
    info: dict[str, Any]
    raw: Sequence[Sequence[Any]]
    if isinstance(spec.source, InlineRows):
        raw, info = spec.source.rows, {"kind": "rows"}
    elif isinstance(spec.source, FileSource):
        raw = _file_rows(db, user, conversation_id, spec, spec.source)
        info = {"kind": "file", "file_id": spec.source.file_id, "sheet": spec.source.sheet}
    else:
        raw, info = _result_rows(db, user, conversation_id, spec)
    if len(raw) > LIMITS.rows:
        raise TableRefused(
            f"The table has more than {LIMITS.rows:,} rows; a table takes at most "
            f"{LIMITS.rows:,}. Filter or summarise first."
        )
    rows, lost, cut = coerce_rows(spec.columns, raw)
    return Snapshot(rows, lost, cut, info)
