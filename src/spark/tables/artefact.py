"""A table as an artefact: what is stored, and how it is read back.

A table is stored as one JSON document (:data:`TABLE_FORMAT`): its title and caption,
its columns (as checked), the snapshot of its rows and where they came from. A table
with buttons also keeps the id of its button set (``buttons_set``), each row's button
ids in its buttons cells, and its checked table-level buttons (``table_buttons``); a
buttons column keeps only each button's kind and label, as the saved calls stay in the
buttons store. It is a
file in the creator's area (kind ``table``, type :data:`TABLE_MIME`), charged to their
quota like any other, and at most ``LIMITS.stored_bytes``.

Reading one back checks it again exactly as a new definition is checked and coerces
its rows again, so a stored file that was changed or damaged is refused rather than
drawn. Recently read tables are kept in a small cache by the hash of their bytes.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from spark.files.titles import TITLE_LIMIT, clean_text, require_title
from spark.preview.kinds import TABLE_TYPE
from spark.tables.schema import LIMITS
from spark.tables.snapshot import coerce_rows
from spark.tables.validate import Column, InlineRows, TableRefused, validate

__all__ = [
    "TABLE_FORMAT",
    "TABLE_MIME",
    "StoredTable",
    "caption_text",
    "new_table",
    "read_artefact",
    "table_document",
]

TABLE_FORMAT: Final = "spark-table/1"
TABLE_MIME: Final = TABLE_TYPE
_CACHE_SIZE: Final = 16


@dataclass(frozen=True)
class StoredTable:
    title: str
    caption: str
    columns: tuple[Column, ...]
    rows: tuple[tuple[Any, ...], ...]
    source: dict[str, Any] = field(default_factory=dict)
    buttons_set: str | None = None
    table_buttons: tuple[Mapping[str, Any], ...] = ()

    @property
    def visible(self) -> tuple[Column, ...]:
        return tuple(c for c in self.columns if not c.hidden)

    @property
    def button_columns(self) -> tuple[Column, ...]:
        return tuple(c for c in self.columns if c.type == "buttons")

    def position(self, key: str) -> int:
        """The index of a column's cells in each row."""
        return next(n for n, c in enumerate(self.columns) if c.key == key)

    def column(self, key: str) -> Column | None:
        return next((c for c in self.columns if c.key == key), None)


def caption_text(value: Any) -> str:
    """A caption as plain text, refusing one that is too long."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise TableRefused("caption must be text.")
    cleaned = clean_text(value, limit=LIMITS.caption + 1)
    if len(cleaned) > LIMITS.caption:
        raise TableRefused(f"caption is longer than {LIMITS.caption} characters; shorten it.")
    return cleaned


def new_table(
    title: Any,
    caption: Any,
    columns: Sequence[Column],
    rows: Sequence[Sequence[Any]],
    source: dict[str, Any],
    *,
    buttons_set: str | None = None,
    table_buttons: Sequence[Mapping[str, Any]] = (),
) -> StoredTable:
    """A table to store, its title and caption neutralised as text."""
    return StoredTable(
        require_title(title),
        caption_text(caption),
        tuple(columns),
        tuple(tuple(r) for r in rows),
        dict(source),
        buttons_set,
        tuple(dict(b) for b in table_buttons),
    )


def table_document(table: StoredTable) -> bytes:
    """The stored JSON of a table; refuses one past the stored size limit."""
    body = {
        "format": TABLE_FORMAT,
        "title": table.title,
        "caption": table.caption,
        "columns": [c.stored() for c in table.columns],
        "rows": [list(r) for r in table.rows],
        "source": table.source,
    }
    if table.buttons_set is not None:
        body["buttons_set"] = table.buttons_set
    if table.table_buttons:
        body["table_buttons"] = [dict(b) for b in table.table_buttons]
    raw = json.dumps(body, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if len(raw) > LIMITS.stored_bytes:
        raise TableRefused(
            f"The table is too large to keep ({len(raw) // (1024 * 1024)} MB; at most "
            f"{LIMITS.stored_bytes // (1024 * 1024)} MB). Use fewer rows or columns, or "
            "shorter text."
        )
    return raw


_cache: OrderedDict[str, StoredTable] = OrderedDict()
_lock = threading.Lock()


def _parse(raw: bytes) -> StoredTable:
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise TableRefused("This file is not a table.") from exc
    if not isinstance(body, dict) or body.get("format") != TABLE_FORMAT:
        raise TableRefused("This file is not a table.")
    spec = validate(
        {
            "columns": body.get("columns"),
            "rows": body.get("rows"),
            "table_buttons": body.get("table_buttons"),
        }
    )
    rows = spec.source.rows if isinstance(spec.source, InlineRows) else ()
    coerced, _, _ = coerce_rows(spec.columns, rows)
    source = body.get("source")
    buttons_set = body.get("buttons_set")
    return StoredTable(
        clean_text(body.get("title"), limit=TITLE_LIMIT) or "Untitled",
        caption_text(body.get("caption")),
        spec.columns,
        coerced,
        source if isinstance(source, dict) else {},
        buttons_set if isinstance(buttons_set, str) and buttons_set else None,
        spec.table_buttons,
    )


def read_artefact(raw: bytes) -> StoredTable:
    """A stored table, checked again; raises :class:`TableRefused`."""
    digest = hashlib.sha256(raw).hexdigest()
    with _lock:
        hit = _cache.get(digest)
        if hit is not None:
            _cache.move_to_end(digest)
            return hit
    table = _parse(raw)
    with _lock:
        _cache[digest] = table
        while len(_cache) > _CACHE_SIZE:
            _cache.popitem(last=False)
    return table
