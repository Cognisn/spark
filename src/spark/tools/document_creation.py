"""Document creation tools: create Word, Excel, PowerPoint and PDF files.

Supports headings, paragraphs, lists, images, page layout, richer tables (a header row
repeated on each page in Word, column widths, alignment, number formats, banding,
borders, shading, merged cells and captions) and, in Word, PowerPoint and PDF, charts
and diagrams (SC10, SC12).

A chart or diagram block names an artefact the sender may read (a chart or diagram of
this conversation, by any member, or one of the sender's own, by file id or title), or
carries a chart definition or Mermaid source inline, checked as ``create_chart`` and
``create_diagram`` check them. SPARK renders it to PNG with :mod:`spark.rendering`
(without its title and caption, which the document places as a caption instead).

Every block is checked, and every chart and diagram rendered, before anything is
written: a block that is refused or cannot be drawn refuses the whole document, with
the block and the reason, and no file is made.
"""

from __future__ import annotations

import io
import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Final
from xml.sax.saxutils import escape

from spark import files as files_pkg
from spark.charts.artefact import (
    Chart,
    Diagram,
    caption_text,
    diagram_source,
    read_artefact,
)
from spark.charts.data import find_file, load_file_table
from spark.charts.flowchart_lint import diagram_mistakes
from spark.charts.validate import ChartRefused, FileData, prepare, validate
from spark.database import files as files_db
from spark.database.files import QuotaExceeded
from spark.db.engine import Row
from spark.files.area import BridgeLike, FileAreaNotConfigured
from spark.files.paths import PathRefused
from spark.files.scope import ToolScope
from spark.files.titles import TITLE_LIMIT, TitleRefused, clean_text, require_title
from spark.rendering import RenderError, RenderOptions, configured_settings, render_png

logger = logging.getLogger(__name__)

# Every create tool takes a short title (PC5): stored with the file, shown as its name.
_TITLE_DESCRIPTION = (
    "Required. A short, specific title for the document, such as 'Quarterly sales review' "
    "(no file extension). It names the document in the conversation and is set as its "
    "title metadata."
)

# ---------------------------------------------------------------------------
# The schema parts the three document tools share
# ---------------------------------------------------------------------------

_ROWS: Final[dict[str, Any]] = {
    "type": "array",
    "description": (
        "Table rows; the first is the header unless header_row is false. A cell is text, a "
        "number, or {text, bold, italic, shading, align, colspan, rowspan}; leave out the "
        "cells a span covers, as in HTML."
    ),
    "items": {"type": "array", "items": {}},
}
TABLE_OPTIONS: Final[dict[str, Any]] = {
    "header_row": {
        "type": "boolean",
        "description": "table: the first row is a shaded header, repeated on each page "
        "in Word (default true).",
    },
    "column_widths": {
        "type": "array",
        "items": {"type": "number"},
        "description": "table: column widths in inches, from the first column.",
    },
    "column_alignment": {
        "type": "array",
        "items": {"type": "string", "enum": ["left", "center", "right"]},
        "description": "table: alignment per column (numbers default to right).",
    },
    "column_formats": {
        "type": "array",
        "items": {"type": "string"},
        "description": (
            "table: per column, one of text, integer, decimal, percent, currency, with "
            "places as decimal:1. percent adds % to the number given (12.5 shows 12.5%)."
        ),
    },
    "currency_symbol": {"type": "string", "description": "table: default '$'."},
    "banded": {
        "type": "boolean",
        "description": "table: shade alternate rows (default true).",
    },
    "borders": {
        "type": "string",
        "enum": ["all", "horizontal", "outer", "none"],
        "description": "table: default all.",
    },
    "header_colour": {
        "type": "string",
        "description": "table: header background hex colour (default #4472C4).",
    },
}
FIGURE_OPTIONS: Final[dict[str, Any]] = {
    "artefact": {
        "description": (
            "chart or diagram: the file id (such as 12) or exact title of a chart or diagram "
            "in this conversation or your files."
        ),
    },
    "definition": {
        "type": "object",
        "description": "chart: instead of artefact, a create_chart definition.",
    },
    "source": {
        "type": "string",
        "description": "diagram: instead of artefact, Mermaid text as for create_diagram.",
    },
    "caption": {
        "type": "string",
        "description": (
            "chart, diagram or table: caption text. A chart or diagram named by artefact "
            "defaults to its own caption or title; '' for none."
        ),
    },
}

TOOLS = [
    {
        "name": "create_word",
        "description": (
            "Create a Microsoft Word (.docx) document with rich formatting. "
            "Supports headings, paragraphs, formatted tables, bullet/numbered lists, "
            "bold/italic/underline text, images, charts and diagrams (from create_chart and "
            "create_diagram, or inline), page breaks, and custom styles. "
            "Use get_tool_documentation('create_word') for full formatting guide."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Output file path (.docx)."},
                "content": {
                    "type": "array",
                    "description": "Array of content blocks in order.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "type": {
                                "type": "string",
                                "enum": [
                                    "heading",
                                    "paragraph",
                                    "table",
                                    "list",
                                    "image",
                                    "chart",
                                    "diagram",
                                    "page_break",
                                ],
                            },
                            "text": {"type": "string"},
                            "level": {
                                "type": "integer",
                                "description": "Heading level 1-4.",
                            },
                            "bold": {"type": "boolean"},
                            "italic": {"type": "boolean"},
                            "underline": {"type": "boolean"},
                            "colour": {
                                "type": "string",
                                "description": "Hex colour e.g. '#FF0000'.",
                            },
                            "font_size": {
                                "type": "integer",
                                "description": "Font size in points.",
                            },
                            "alignment": {
                                "type": "string",
                                "enum": ["left", "center", "right", "justify"],
                            },
                            "rows": _ROWS,
                            **TABLE_OPTIONS,
                            "items": {
                                "type": "array",
                                "description": "List items.",
                                "items": {"type": "string"},
                            },
                            "ordered": {
                                "type": "boolean",
                                "description": "Numbered list if true.",
                            },
                            "image_path": {"type": "string"},
                            "width_inches": {
                                "type": "number",
                                "description": "image, chart or diagram width (default 5 "
                                "for an image, 6 for a chart or diagram).",
                            },
                            **FIGURE_OPTIONS,
                        },
                        "required": ["type"],
                    },
                },
                "title": {"type": "string", "description": _TITLE_DESCRIPTION},
                "author": {
                    "type": "string",
                    "description": "Document author metadata.",
                },
            },
            "required": ["path", "title", "content"],
        },
    },
    {
        "name": "create_excel",
        "description": (
            "Create a Microsoft Excel (.xlsx) workbook with formatted sheets. "
            "Supports multiple sheets, column headers with auto-filter, "
            "bold/colour formatting, column widths, number formats, and formulas. "
            "Use get_tool_documentation('create_excel') for full formatting guide."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Output file path (.xlsx)."},
                "sheets": {
                    "type": "array",
                    "description": "Array of sheet definitions.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "description": "Sheet name."},
                            "headers": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Column header labels.",
                            },
                            "rows": {
                                "type": "array",
                                "description": "Data rows.",
                                "items": {
                                    "type": "array",
                                    "items": {},
                                },
                            },
                            "column_widths": {
                                "type": "array",
                                "items": {"type": "number"},
                                "description": "Column widths in characters.",
                            },
                            "header_colour": {
                                "type": "string",
                                "description": "Header background hex colour.",
                            },
                            "auto_filter": {
                                "type": "boolean",
                                "description": "Enable auto-filter on headers.",
                            },
                            "freeze_panes": {
                                "type": "string",
                                "description": "Cell ref to freeze at e.g. 'A2'.",
                            },
                        },
                        "required": ["name", "rows"],
                    },
                },
                "title": {"type": "string", "description": _TITLE_DESCRIPTION},
                "author": {
                    "type": "string",
                    "description": "Workbook author metadata.",
                },
            },
            "required": ["path", "title", "sheets"],
        },
    },
    {
        "name": "create_powerpoint",
        "description": (
            "Create a Microsoft PowerPoint (.pptx) presentation. "
            "Supports title slides, content slides with bullet points, "
            "formatted tables, images, charts and diagrams (from create_chart and "
            "create_diagram, or inline), two-column layouts, and custom colours. "
            "Use get_tool_documentation('create_powerpoint') for full formatting guide."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Output file path (.pptx)."},
                "slides": {
                    "type": "array",
                    "description": "Array of slide definitions.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "layout": {
                                "type": "string",
                                "enum": [
                                    "title",
                                    "content",
                                    "two_column",
                                    "table",
                                    "image",
                                    "chart",
                                    "diagram",
                                    "blank",
                                ],
                                "description": "Slide layout type.",
                            },
                            "title": {"type": "string"},
                            "subtitle": {"type": "string"},
                            "bullets": {
                                "type": "array",
                                "items": {"type": "string"},
                            },
                            "left_bullets": {
                                "type": "array",
                                "items": {"type": "string"},
                            },
                            "right_bullets": {
                                "type": "array",
                                "items": {"type": "string"},
                            },
                            "rows": _ROWS,
                            **TABLE_OPTIONS,
                            "image_path": {"type": "string"},
                            **FIGURE_OPTIONS,
                            "width_inches": {
                                "type": "number",
                                "description": "chart or diagram: largest width (default "
                                "9, the slide's width); it is shrunk to fit under the title.",
                            },
                            "alignment": {
                                "type": "string",
                                "enum": ["left", "center", "right"],
                                "description": "chart or diagram: default center.",
                            },
                            "notes": {"type": "string"},
                        },
                        "required": ["layout"],
                    },
                },
                "title": {"type": "string", "description": _TITLE_DESCRIPTION},
                "author": {
                    "type": "string",
                    "description": "Presentation author metadata.",
                },
            },
            "required": ["path", "title", "slides"],
        },
    },
    {
        "name": "create_pdf",
        "description": (
            "Create a PDF document with formatted content. "
            "Supports headings, paragraphs, formatted tables, bullet lists, images, charts "
            "and diagrams (from create_chart and create_diagram, or inline), page breaks, "
            "and custom fonts/colours. "
            "Use get_tool_documentation('create_pdf') for full formatting guide."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Output file path (.pdf)."},
                "content": {
                    "type": "array",
                    "description": "Array of content blocks in order.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "type": {
                                "type": "string",
                                "enum": [
                                    "heading",
                                    "paragraph",
                                    "table",
                                    "list",
                                    "image",
                                    "chart",
                                    "diagram",
                                    "page_break",
                                    "spacer",
                                ],
                            },
                            "text": {"type": "string"},
                            "level": {"type": "integer"},
                            "bold": {"type": "boolean"},
                            "italic": {"type": "boolean"},
                            "colour": {"type": "string"},
                            "font_size": {"type": "integer"},
                            "alignment": {
                                "type": "string",
                                "enum": ["left", "center", "right"],
                            },
                            "rows": _ROWS,
                            **TABLE_OPTIONS,
                            "items": {
                                "type": "array",
                                "items": {"type": "string"},
                            },
                            "image_path": {"type": "string"},
                            **FIGURE_OPTIONS,
                            "width": {
                                "type": "number",
                                "description": "image, chart or diagram width in inches.",
                            },
                            "height": {
                                "type": "number",
                                "description": "Spacer height in points.",
                            },
                        },
                        "required": ["type"],
                    },
                },
                "title": {"type": "string", "description": _TITLE_DESCRIPTION},
                "author": {
                    "type": "string",
                    "description": "Document author metadata.",
                },
                "page_size": {
                    "type": "string",
                    "enum": ["A4", "letter"],
                    "description": "Page size. Default: A4.",
                },
            },
            "required": ["path", "title", "content"],
        },
    },
]


def get_tools() -> list[dict[str, Any]]:
    """Return document creation tool definitions."""
    return list(TOOLS)


_LABELS = {
    "create_word": "Word document",
    "create_excel": "Excel workbook",
    "create_powerpoint": "PowerPoint presentation",
    "create_pdf": "PDF document",
}

ImageResolver = Callable[[str], str | None]


def _image_resolver(scope: ToolScope) -> ImageResolver:
    """Images may only come from inside the scope; anything else is left out."""

    def resolve(raw: str) -> str | None:
        if not raw:
            return None
        try:
            path = scope.resolve(raw)
        except PathRefused:
            logger.warning("Image outside the permitted area left out of a document")
            return None
        return str(path) if path.is_file() else None

    return resolve


_MIME = {
    "create_word": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "create_excel": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "create_powerpoint": (
        "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    ),
    "create_pdf": "application/pdf",
}


def execute(tool_name: str, tool_input: dict[str, Any], *, scope: ToolScope) -> str:
    """Execute a document creation tool, writing only inside ``scope``.

    The required title is neutralised as text, stored with the file (kind
    ``document``) and named in the answer with the new file's id (PC5). Raises
    :class:`~spark.files.titles.TitleRefused` for a missing, blank or over-long title
    and :class:`~spark.files.paths.PathRefused` for an output path outside the scope,
    before anything is written, and in server mode
    :class:`~spark.database.files.QuotaExceeded` when the document would exceed the
    user's quota (nothing is written then).

    Every table is checked and every chart and diagram rendered before anything is
    written; a block that cannot be made is answered "The document was not made:"
    with the block and the reason, and no file is written.
    """
    creators: dict[str, Creator] = {
        "create_word": _create_word,
        "create_excel": _create_excel,
        "create_powerpoint": _create_powerpoint,
        "create_pdf": _create_pdf,
    }
    creator = creators.get(tool_name)
    if creator is None:
        return f"Unknown document creation tool: {tool_name}"

    title = require_title(tool_input.get("title"))
    target = scope.resolve(str(tool_input["path"]))
    images = _image_resolver(scope)
    details: list[str] = []
    document = {**tool_input, "title": title}
    try:
        parts = _prepare(tool_name, document, scope)
    except DocumentRefused as refused:
        return f"The document was not made: {refused}"

    def write(path: Path) -> None:
        details.append(creator(path, document, images, parts))

    try:
        _, file_id = scope.write_artefact(
            target, write, title=title, kind="document", mime_type=_MIME[tool_name]
        )
    except (PathRefused, QuotaExceeded):
        raise
    except Exception as e:
        logger.error("Document creation error (%s): %s", tool_name, e, exc_info=True)
        return f"Error creating document: {e}"
    made = f'{_LABELS[tool_name]} "{title}" created: {scope.show(target)}'
    made += details[0] if details else ""
    if file_id is None:
        return f"{made}."
    if scope.is_server:
        return f"{made}, file {file_id}."
    return f"{made}, kept in your files as file {file_id}."


# ---------------------------------------------------------------------------
# Preparing a document: every table checked, every figure rendered, before writing
# ---------------------------------------------------------------------------


class DocumentRefused(ValueError):
    """A block that cannot be made; the message names the block and the reason."""


# Rendered at three times, a figure has about 290 pixels to the inch on a page and 220
# on a slide.
SCALE: Final = 3.0
_MIN_CSS, _MAX_CSS = 320, 2400


@dataclass(frozen=True)
class _Page:
    """How a tool's figures are sized, in inches.

    ``px_per_inch`` is how many CSS pixels a placed inch holds: a chart's 12 pixel
    labels print at 9 points on a page (96) and 12 points on a slide (72), which is
    read from further away.
    """

    default_width: float
    max_width: float
    px_per_inch: int


# A Word page (Letter, 1 inch margins), a PDF page (A4 or Letter, 0.75 inch margins)
# and a slide (10 inches wide, 0.5 inch margins).
_PAGES: Final[dict[str, _Page]] = {
    "create_word": _Page(6.0, 6.5, 96),
    "create_pdf": _Page(6.0, 6.75, 96),
    "create_powerpoint": _Page(9.0, 9.0, 72),
}
_ARTEFACT_KINDS: Final = ("chart", "diagram")
_MISTAKES_SHOWN: Final = 3


@dataclass(frozen=True)
class Figure:
    """A rendered chart or diagram, ready to place.

    ``width`` is the widest it should be placed, in inches: the width asked for, or its
    natural width when that is smaller (a small diagram is never enlarged). ``ratio`` is
    its height over its width.
    """

    png: bytes
    width: float
    ratio: float
    caption: str
    alignment: str


@dataclass(frozen=True)
class Parts:
    """What :func:`_prepare` made, by block (or slide) index."""

    figures: dict[int, Figure]
    tables: dict[int, TableSpec]


Creator = Callable[[Path, dict[str, Any], ImageResolver, Parts], str]
Sender = tuple[str, BridgeLike, int | None]


def _prepare(tool_name: str, document: dict[str, Any], scope: ToolScope) -> Parts:
    """Check every table and render every chart and diagram of the document.

    Raises :class:`DocumentRefused` naming the first block that cannot be made.
    """
    parts = Parts({}, {})
    if tool_name == "create_excel":
        return parts
    slides = tool_name == "create_powerpoint"
    blocks = document.get("slides" if slides else "content") or []
    if not isinstance(blocks, list):
        raise DocumentRefused(f"{'slides' if slides else 'content'} must be a list.")
    renderer = _Renderer(tool_name, scope)
    for index, block in enumerate(blocks):
        if not isinstance(block, dict):
            continue
        kind = str(block.get("layout" if slides else "type") or "")
        where = f"{'slide' if slides else 'block'} {index + 1} ({kind})"
        try:
            if kind == "table" and block.get("rows") is not None:
                spec = table_spec(block)
                if spec is not None:
                    parts.tables[index] = spec
            elif kind in _ARTEFACT_KINDS:
                parts.figures[index] = renderer.figure(block, kind)
        except (DocumentRefused, ChartRefused, TitleRefused) as exc:
            raise DocumentRefused(f"{where}: {exc}") from exc
    return parts


class _Renderer:
    """Finds and renders the figures of one document for its sender."""

    def __init__(self, tool_name: str, scope: ToolScope) -> None:
        self.page = _PAGES[tool_name]
        self.width_key = "width" if tool_name == "create_pdf" else "width_inches"
        self.sender = _sender(scope)

    def figure(self, block: dict[str, Any], kind: str) -> Figure:
        width = self._width(block)
        alignment = _alignment(block.get("alignment"), "alignment") or "center"
        artefact, default_caption = self._artefact(block, kind)
        caption = default_caption
        if block.get("caption") is not None:
            caption = caption_text(block.get("caption"))
        try:
            settings = configured_settings()
        except ValueError as exc:
            raise DocumentRefused(f"it could not be drawn: {exc}") from exc
        css = max(_MIN_CSS, min(_MAX_CSS, round(width * self.page.px_per_inch)))
        try:
            drawn = render_png(artefact, RenderOptions(width=css, scale=SCALE), settings)
        except RenderError as exc:
            raise DocumentRefused(f"it could not be drawn: {exc}") from exc
        natural = drawn.css_width / self.page.px_per_inch
        return Figure(
            drawn.png,
            min(width, natural),
            drawn.css_height / drawn.css_width,
            caption,
            alignment,
        )

    def _width(self, block: dict[str, Any]) -> float:
        raw = block.get(self.width_key)
        if raw is None:
            return self.page.default_width
        if isinstance(raw, bool) or not isinstance(raw, int | float) or raw <= 0:
            raise DocumentRefused(f"{self.width_key} must be a number of inches.")
        return min(float(raw), self.page.max_width)

    def _artefact(self, block: dict[str, Any], kind: str) -> tuple[Chart | Diagram, str]:
        """The artefact to draw, without its title and caption, and its default caption."""
        inline_key, other_key = (
            ("definition", "source") if kind == "chart" else ("source", "definition")
        )
        if block.get(other_key) is not None:
            raise DocumentRefused(f"a {kind} block takes {inline_key}, not {other_key}.")
        ref, inline = block.get("artefact"), block.get(inline_key)
        if (ref is None) == (inline is None):
            raise DocumentRefused(
                f"give artefact, or {inline_key}, but not both: artefact names a {kind} "
                f"made with create_{kind} by its file id or title."
            )
        if inline is not None:
            return self._inline(inline, kind), ""
        if self.sender is None:
            raise DocumentRefused("naming a chart or diagram needs your file area.")
        row = _find_artefact(ref, self.sender)
        stored = _read_artefact(row)
        return replace(stored, title="", caption=""), stored.caption or stored.title

    def _inline(self, inline: Any, kind: str) -> Chart | Diagram:
        if kind == "diagram":
            source = diagram_source(inline)
            mistakes = diagram_mistakes(source)
            if mistakes:
                listed = "; ".join(str(m) for m in mistakes[:_MISTAKES_SHOWN])
                raise DocumentRefused(f"Mermaid cannot draw it as written: {listed}")
            return Diagram("", "", source)
        spec = validate(inline)
        if isinstance(spec.data, FileData):
            if self.sender is None:
                raise DocumentRefused("a chart that reads a file needs your file area.")
            user, db, conversation_id = self.sender
            table = load_file_table(db, user, conversation_id, spec.data)
        else:
            table = spec.data
        return Chart("", "", prepare(spec, table))


def _sender(scope: ToolScope) -> Sender | None:
    """Who the document is made for, with the bridge and conversation, when known."""
    if scope.db is None:
        return None
    if scope.is_server:
        user, conversation_id = scope.user_guid, scope.conversation_id
    elif scope.keeper is not None:
        user, conversation_id = scope.keeper.user_guid, scope.keeper.conversation_id
    else:
        return None
    return (user, scope.db, conversation_id) if user else None


def _find_artefact(ref: Any, sender: Sender) -> Row:
    """The chart or diagram ``ref`` names: by file id, one of this conversation's files
    or one of the sender's own (:func:`spark.charts.data.find_file`); by title, this
    conversation's artefacts first, then the sender's own files. Nothing else is read."""
    user, db, conversation_id = sender
    if isinstance(ref, bool) or not isinstance(ref, int | str):
        raise DocumentRefused("artefact must be a file id or the title of a chart or diagram.")
    if isinstance(ref, int) or ref.strip().isdigit():
        file_id = int(ref)
        row = find_file(db, user, conversation_id, file_id)
        if row["kind"] not in _ARTEFACT_KINDS:
            raise DocumentRefused(
                f"File {file_id} is not a chart or a diagram; make one with create_chart or "
                "create_diagram."
            )
        return row
    wanted = clean_text(ref, limit=TITLE_LIMIT)
    if not wanted:
        raise DocumentRefused("artefact must be a file id or the title of a chart or diagram.")
    folded = wanted.casefold()

    def titled(rows: list[Row]) -> list[Row]:
        return [
            r
            for r in rows
            if r["kind"] in _ARTEFACT_KINDS and str(r["title"] or "").casefold() == folded
        ]

    matches: list[Row] = []
    if conversation_id is not None:
        matches = titled(db.call(files_db.list_conversation_artefacts, user, conversation_id))
    if not matches:
        matches = titled(db.call(files_db.list_user_files, user))
    if not matches:
        raise DocumentRefused(
            f'No chart or diagram titled "{wanted}" is in this conversation or your files.'
        )
    if len(matches) > 1:
        listed = ", ".join(f"file {r['id']}" for r in matches)
        raise DocumentRefused(
            f'Several charts or diagrams are titled "{wanted}" ({listed}); name one by its '
            "file id."
        )
    return matches[0]


def _read_artefact(row: Row) -> Chart | Diagram:
    """The stored chart or diagram, checked again as the chart page checks it."""
    try:
        with files_pkg.file_store().open(str(row["user_guid"]), str(row["storage_key"])) as handle:
            raw: bytes = handle.read()
    except FileAreaNotConfigured as exc:
        raise DocumentRefused(f"file storage is not available: {exc}.") from exc
    except (FileNotFoundError, OSError, PathRefused) as exc:
        raise DocumentRefused(f"File {row['id']} is no longer stored.") from exc
    return read_artefact(raw)


def _alignment(value: Any, name: str) -> str | None:
    """left, center or right (centre and justify read as center), or None when not given."""
    if value is None:
        return None
    if isinstance(value, str):
        chosen = value.strip().lower()
        if chosen in ("left", "right"):
            return chosen
        if chosen in ("center", "centre", "justify"):
            return "center"
    raise DocumentRefused(f"{name} must be left, center or right.")


# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------

MAX_COLUMNS: Final = 63  # Word's limit
MAX_ROWS: Final = 5000
HEADER_COLOUR: Final = "4472C4"
BAND_COLOUR: Final = "F2F2F2"
BORDER_COLOUR: Final = "BFBFBF"
BORDERS: Final = ("all", "horizontal", "outer", "none")
FORMATS: Final = ("text", "integer", "decimal", "percent", "currency")
_PLACES: Final[dict[str, int]] = {
    "integer": 0,
    "decimal": 2,
    "percent": 1,
    "currency": 2,
}
_FORMAT = re.compile(r"(text|integer|decimal|percent|currency)(?::([0-6]))?")
_NUMBER = re.compile(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)?(?:\.\d+)?")
_HEX = re.compile(r"#?([0-9A-Fa-f]{6})")
_CAPTION_LIMIT: Final = 300


@dataclass(frozen=True)
class TableCell:
    """One cell as placed: its top-left position, spans, text and style."""

    row: int
    col: int
    text: str
    rowspan: int = 1
    colspan: int = 1
    bold: bool = False
    italic: bool = False
    shading: str | None = None
    align: str | None = None


@dataclass(frozen=True)
class TableSpec:
    """A checked table, placed on its grid; ``align`` is each column's alignment."""

    cells: tuple[TableCell, ...]
    rows: int
    cols: int
    header: bool
    widths: tuple[float | None, ...]
    align: tuple[str, ...]
    banded: bool
    borders: str
    header_colour: str
    caption: str

    def body_index(self, row: int) -> int:
        """The row's place among the body rows (the header is -1)."""
        return row - 1 if self.header else row


def _colour(value: Any, name: str, example: str) -> str | None:
    if value is None:
        return None
    match = _HEX.fullmatch(value.strip()) if isinstance(value, str) else None
    if match is None:
        raise DocumentRefused(f"{name} must be a hex colour such as {example}.")
    return match.group(1).upper()


def _span(value: Any, name: str) -> int:
    if value is None:
        return 1
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise DocumentRefused(f"{name} must be a whole number of at least 1.")
    return value


def _cell_value(cell: Any) -> tuple[Any, dict[str, Any]]:
    """The raw value of a cell and its options."""
    if isinstance(cell, dict):
        return cell.get("text"), cell
    if cell is None or isinstance(cell, str | int | float):
        return cell, {}
    raise DocumentRefused("a cell must be text, a number or an object with text.")


def _format(raw: Any, fmt: tuple[str, int], symbol: str) -> str | None:
    """``raw`` in the column's number format, or None when it is not a number."""
    kind, places = fmt
    if isinstance(raw, bool) or kind == "text":
        return None
    if isinstance(raw, int | float):
        text = str(raw)
    elif isinstance(raw, str) and raw.strip() and _NUMBER.fullmatch(raw.strip()):
        text = raw.strip().replace(",", "")
    else:
        return None
    try:
        number = Decimal(text).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return None
    sign = "-" if number < 0 else ""
    digits = f"{abs(number):,.{places}f}"
    if kind == "percent":
        return f"{sign}{digits}%"
    if kind == "currency":
        return f"{sign}{symbol}{digits}"
    return f"{sign}{digits}"


def _plain(raw: Any) -> str:
    return "" if raw is None else str(raw)


def _list_option(block: dict[str, Any], name: str, cols: int) -> list[Any]:
    value = block.get(name)
    if value is None:
        return []
    if not isinstance(value, list):
        raise DocumentRefused(f"{name} must be a list, one entry per column.")
    if len(value) > cols:
        raise DocumentRefused(f"{name} has {len(value)} entries; the table has {cols} columns.")
    return value


def _formats(block: dict[str, Any], cols: int) -> list[tuple[str, int]]:
    out: list[tuple[str, int]] = []
    for entry in _list_option(block, "column_formats", cols):
        match = _FORMAT.fullmatch(entry.strip()) if isinstance(entry, str) else None
        if entry is None:
            out.append(("text", 0))
            continue
        if match is None:
            raise DocumentRefused(
                f'column_formats: "{clean_text(entry, limit=40)}" is not a format; use text, '
                "integer, decimal, percent or currency, with places as decimal:1."
            )
        kind = match.group(1)
        out.append((kind, int(match.group(2)) if match.group(2) else _PLACES.get(kind, 0)))
    return out + [("text", 0)] * (cols - len(out))


def _widths(block: dict[str, Any], cols: int) -> tuple[float | None, ...]:
    widths: list[float | None] = []
    for entry in _list_option(block, "column_widths", cols):
        if isinstance(entry, bool) or not isinstance(entry, int | float) or entry <= 0:
            raise DocumentRefused("column_widths must be positive numbers of inches.")
        widths.append(float(entry))
    return tuple(widths + [None] * (cols - len(widths)))


def _place(
    rows: list[Any],
) -> tuple[list[tuple[int, int, Any, dict[str, Any], int, int]], int]:
    """Place the cells on the grid as HTML does: each row's cells left to right, skipping
    positions a span from above covers. Returns the placed cells and the column count."""
    taken: set[tuple[int, int]] = set()
    placed: list[tuple[int, int, Any, dict[str, Any], int, int]] = []
    cols = 0
    for r, row in enumerate(rows):
        c = 0
        for cell in row:
            raw, options = _cell_value(cell)
            rowspan, colspan = (
                _span(options.get("rowspan"), "rowspan"),
                _span(options.get("colspan"), "colspan"),
            )
            while (r, c) in taken:
                c += 1
            if r + rowspan > len(rows):
                raise DocumentRefused("rowspan runs past the last row.")
            if c + colspan > MAX_COLUMNS:
                raise DocumentRefused(f"a table has at most {MAX_COLUMNS} columns.")
            for dr in range(rowspan):
                for dc in range(colspan):
                    taken.add((r + dr, c + dc))
            placed.append((r, c, raw, options, rowspan, colspan))
            c += colspan
            cols = max(cols, c)
    # Positions nobody filled (short rows) become empty cells.
    for r in range(len(rows)):
        for c in range(cols):
            if (r, c) not in taken:
                placed.append((r, c, None, {}, 1, 1))
    placed.sort(key=lambda p: (p[0], p[1]))
    return placed, cols


def table_spec(block: dict[str, Any]) -> TableSpec | None:
    """The table a block describes, checked and placed; None for no rows.

    Raises :class:`DocumentRefused` with what to change.
    """
    rows = block.get("rows")
    if not isinstance(rows, list) or not all(isinstance(r, list) for r in rows):
        raise DocumentRefused("rows must be a list of rows, each a list of cells.")
    if not rows:
        return None
    if len(rows) > MAX_ROWS:
        raise DocumentRefused(f"a table has at most {MAX_ROWS} rows.")
    placed, cols = _place(rows)
    if cols == 0:
        return None
    header = block.get("header_row", True) is not False
    formats = _formats(block, cols)
    aligns = [
        _alignment(a, "column_alignment") for a in _list_option(block, "column_alignment", cols)
    ]
    aligns += [None] * (cols - len(aligns))
    column_align = tuple(
        a or ("left" if formats[i][0] == "text" else "right") for i, a in enumerate(aligns)
    )
    symbol = block.get("currency_symbol", "$")
    if not isinstance(symbol, str) or len(symbol.strip()) > 4:
        raise DocumentRefused("currency_symbol must be a short symbol such as $ or €.")
    borders = block.get("borders", "all")
    if borders not in BORDERS:
        raise DocumentRefused("borders must be all, horizontal, outer or none.")
    header_colour = _colour(block.get("header_colour"), "header_colour", "#4472C4")
    caption = block.get("caption")
    if caption is not None and not isinstance(caption, str):
        raise DocumentRefused("caption must be text.")
    cells: list[TableCell] = []
    for r, c, raw, options, rowspan, colspan in placed:
        body = not (header and r == 0)
        text = (_format(raw, formats[c], symbol.strip()) if body else None) or _plain(raw)
        cells.append(
            TableCell(
                r,
                c,
                text,
                rowspan,
                colspan,
                bool(options.get("bold")),
                bool(options.get("italic")),
                _colour(options.get("shading"), "shading", "#FFF2CC"),
                _alignment(options.get("align"), "align"),
            )
        )
    return TableSpec(
        tuple(cells),
        len(rows),
        cols,
        header,
        _widths(block, cols),
        column_align,
        block.get("banded", True) is not False,
        str(borders),
        header_colour or HEADER_COLOUR,
        clean_text(caption, limit=_CAPTION_LIMIT) if caption else "",
    )


def _cell_fill(spec: TableSpec, cell: TableCell) -> str | None:
    """A cell's background: its own shading, the header colour, or the band."""
    if cell.shading:
        return cell.shading
    index = spec.body_index(cell.row)
    if index < 0:
        return spec.header_colour
    if spec.banded and index % 2 == 1:
        return BAND_COLOUR
    return None


def _cell_align(spec: TableSpec, cell: TableCell) -> str:
    return cell.align or spec.align[cell.col]


def _fill_widths(widths: Sequence[float | None], total: float) -> list[float]:
    """Each column's width in inches: those given, the rest sharing what is left."""
    given = sum(w for w in widths if w is not None)
    rest = [w for w in widths if w is None]
    share = max(0.5, (total - given) / len(rest)) if rest else 0.0
    return [share if w is None else w for w in widths]


# ---------------------------------------------------------------------------
# Word (.docx)
# ---------------------------------------------------------------------------

_WORD_EDGES: Final[dict[str, frozenset[str]]] = {
    "all": frozenset({"top", "left", "bottom", "right", "insideH", "insideV"}),
    "horizontal": frozenset({"top", "bottom", "insideH"}),
    "outer": frozenset({"top", "left", "bottom", "right"}),
    "none": frozenset(),
}
# A Word page's width between the margins (the default template: Letter, 1 inch margins).
_WORD_TEXT_WIDTH: Final = 6.5


def _word_insert(parent: Any, child: Any, before: Sequence[str]) -> None:
    """Put ``child`` into ``parent`` ahead of the first of the ``before`` elements, so the
    element order Word requires is kept."""
    from docx.oxml.ns import qn

    for tag in before:
        found = parent.find(qn(tag))
        if found is not None:
            found.addprevious(child)
            return
    parent.append(child)


def _word_shade(cell: Any, colour: str) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), colour)
    _word_insert(
        cell._tc.get_or_add_tcPr(),
        shd,
        (
            "w:noWrap",
            "w:tcMar",
            "w:textDirection",
            "w:tcFitText",
            "w:vAlign",
            "w:hideMark",
        ),
    )


def _word_borders(table: Any, borders: str) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    element = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        line = OxmlElement(f"w:{edge}")
        if edge in _WORD_EDGES[borders]:
            line.set(qn("w:val"), "single")
            line.set(qn("w:sz"), "4")
            line.set(qn("w:space"), "0")
            line.set(qn("w:color"), BORDER_COLOUR)
        else:
            line.set(qn("w:val"), "nil")
        element.append(line)
    _word_insert(
        table._tbl.tblPr,
        element,
        ("w:shd", "w:tblLayout", "w:tblCellMar", "w:tblLook", "w:tblCaption"),
    )


def _word_table(doc: Any, spec: TableSpec) -> None:
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.shared import Inches, RGBColor

    align = {
        "left": WD_ALIGN_PARAGRAPH.LEFT,
        "center": WD_ALIGN_PARAGRAPH.CENTER,
        "right": WD_ALIGN_PARAGRAPH.RIGHT,
    }
    if spec.caption:
        caption = doc.add_paragraph(spec.caption, style="Caption")
        caption.paragraph_format.keep_with_next = True
    table = doc.add_table(rows=spec.rows, cols=spec.cols)
    _word_borders(table, spec.borders)
    if any(w is not None for w in spec.widths):
        table.autofit = False
        for i, width in enumerate(_fill_widths(spec.widths, _WORD_TEXT_WIDTH)):
            table.columns[i].width = Inches(width)
            for row in table.rows:
                row.cells[i].width = Inches(width)
    if spec.header:
        # The header row repeats at the top of each page the table runs onto.
        table.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
    for cell in spec.cells:
        if cell.rowspan > 1 or cell.colspan > 1:
            table.cell(cell.row, cell.col).merge(
                table.cell(cell.row + cell.rowspan - 1, cell.col + cell.colspan - 1)
            )
    for cell in spec.cells:
        target = table.cell(cell.row, cell.col)
        target.text = cell.text
        paragraph = target.paragraphs[0]
        paragraph.alignment = align[_cell_align(spec, cell)]
        header = spec.body_index(cell.row) < 0
        for run in paragraph.runs:
            run.bold = True if header or cell.bold else None
            if cell.italic:
                run.italic = True
            if header and not cell.shading:
                run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
        fill = _cell_fill(spec, cell)
        if fill:
            _word_shade(target, fill)


def _word_figure(doc: Any, figure: Figure) -> None:
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Inches

    align = {
        "left": WD_ALIGN_PARAGRAPH.LEFT,
        "center": WD_ALIGN_PARAGRAPH.CENTER,
        "right": WD_ALIGN_PARAGRAPH.RIGHT,
    }[figure.alignment]
    doc.add_picture(io.BytesIO(figure.png), width=Inches(figure.width))
    picture = doc.paragraphs[-1]
    picture.alignment = align
    if figure.caption:
        picture.paragraph_format.keep_with_next = True
        caption = doc.add_paragraph(figure.caption, style="Caption")
        caption.alignment = align


def _create_word(
    path: Path, tool_input: dict[str, Any], images: ImageResolver, parts: Parts
) -> str:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Inches, Pt, RGBColor

    doc = Document()

    # Metadata
    if tool_input.get("title"):
        doc.core_properties.title = tool_input["title"]
    if tool_input.get("author"):
        doc.core_properties.author = tool_input["author"]

    align_map = {
        "left": WD_ALIGN_PARAGRAPH.LEFT,
        "center": WD_ALIGN_PARAGRAPH.CENTER,
        "right": WD_ALIGN_PARAGRAPH.RIGHT,
        "justify": WD_ALIGN_PARAGRAPH.JUSTIFY,
    }

    for index, block in enumerate(tool_input.get("content", [])):
        block_type = block.get("type", "")

        if block_type == "heading":
            level = min(max(block.get("level", 1), 1), 4)
            p = doc.add_heading(block.get("text", ""), level=level)
            if block.get("alignment"):
                p.alignment = align_map.get(block["alignment"])

        elif block_type == "paragraph":
            p = doc.add_paragraph()
            if block.get("alignment") in align_map:
                p.alignment = align_map[block["alignment"]]
            run = p.add_run(block.get("text", ""))
            if block.get("bold"):
                run.bold = True
            if block.get("italic"):
                run.italic = True
            if block.get("underline"):
                run.underline = True
            if block.get("font_size"):
                run.font.size = Pt(block["font_size"])
            if block.get("colour"):
                try:
                    hex_colour = block["colour"].lstrip("#")
                    run.font.color.rgb = RGBColor(
                        int(hex_colour[0:2], 16),
                        int(hex_colour[2:4], 16),
                        int(hex_colour[4:6], 16),
                    )
                except (ValueError, IndexError):
                    pass

        elif block_type == "table":
            spec = parts.tables.get(index)
            if spec is not None:
                _word_table(doc, spec)

        elif block_type == "list":
            items = block.get("items", [])
            ordered = block.get("ordered", False)
            for i, item in enumerate(items):
                style = "List Number" if ordered else "List Bullet"
                doc.add_paragraph(item, style=style)

        elif block_type == "image":
            img_path = images(block.get("image_path", ""))
            if img_path:
                width = Inches(block.get("width_inches", 5))
                doc.add_picture(img_path, width=width)

        elif block_type in _ARTEFACT_KINDS:
            _word_figure(doc, parts.figures[index])

        elif block_type == "page_break":
            doc.add_page_break()  # type: ignore[no-untyped-call]

    doc.save(str(path))
    return ""


# ---------------------------------------------------------------------------
# Excel (.xlsx)
# ---------------------------------------------------------------------------


def _create_excel(
    path: Path, tool_input: dict[str, Any], images: ImageResolver, parts: Parts
) -> str:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    # Remove default sheet
    if wb.active:
        wb.remove(wb.active)

    # Metadata
    if tool_input.get("title"):
        wb.properties.title = tool_input["title"]
    if tool_input.get("author"):
        wb.properties.creator = tool_input["author"]

    for sheet_def in tool_input.get("sheets", []):
        ws = wb.create_sheet(title=sheet_def.get("name", "Sheet"))

        headers = sheet_def.get("headers", [])
        rows = sheet_def.get("rows", [])
        header_colour = sheet_def.get("header_colour", "4472C4")
        header_colour = header_colour.removeprefix("#")

        # Write headers
        if headers:
            header_fill = PatternFill(start_color=header_colour, fill_type="solid")
            header_font = Font(bold=True, color="FFFFFF")
            for col_idx, header in enumerate(headers, 1):
                cell = ws.cell(row=1, column=col_idx, value=header)
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = Alignment(horizontal="center")

        # Write data rows
        start_row = 2 if headers else 1
        for row_idx, row_data in enumerate(rows, start_row):
            for col_idx, value in enumerate(row_data, 1):
                cell = ws.cell(row=row_idx, column=col_idx)
                # Try to parse numbers
                if isinstance(value, str):
                    try:
                        cell.value = float(value) if "." in value else int(value)
                    except (ValueError, TypeError):
                        cell.value = value
                else:
                    cell.value = value

        # Column widths
        col_widths = sheet_def.get("column_widths", [])
        if col_widths:
            for i, width in enumerate(col_widths, 1):
                ws.column_dimensions[get_column_letter(i)].width = width
        else:
            # Auto-size based on content
            max_cols = len(headers) or (len(rows[0]) if rows else 0)
            for col_idx in range(1, max_cols + 1):
                max_len = 10
                for row in ws.iter_rows(min_col=col_idx, max_col=col_idx, values_only=False):
                    for cell in row:
                        if cell.value:
                            max_len = max(max_len, len(str(cell.value)) + 2)
                ws.column_dimensions[get_column_letter(col_idx)].width = min(max_len, 50)

        # Auto-filter
        if sheet_def.get("auto_filter", True) and headers:
            last_col = get_column_letter(len(headers))
            ws.auto_filter.ref = f"A1:{last_col}1"

        # Freeze panes
        freeze = sheet_def.get("freeze_panes", "A2" if headers else None)
        if freeze:
            ws.freeze_panes = freeze

    wb.save(str(path))
    total_rows = sum(len(s.get("rows", [])) for s in tool_input.get("sheets", []))
    return f" ({len(tool_input.get('sheets', []))} sheets, {total_rows} data rows)"


# ---------------------------------------------------------------------------
# PowerPoint (.pptx)
# ---------------------------------------------------------------------------

# The slide's working area (the default template is 10 by 7.5 inches).
_SLIDE_LEFT: Final = 0.5
_SLIDE_WIDTH: Final = 9.0
_SLIDE_BOTTOM: Final = 7.2
_CAPTION_HEIGHT: Final = 0.5
_TABLE_FONT_PT: Final = 12
_CAPTION_GREY: Final = "595959"


def _ppt_rgb(colour: str) -> Any:
    """A PowerPoint colour from six hex digits."""
    from pptx.dml.color import RGBColor

    red, green, blue = (int(colour[i : i + 2], 16) for i in (0, 2, 4))
    return RGBColor(red, green, blue)  # type: ignore[no-untyped-call]


def _ppt_line(tag: str, drawn: bool) -> Any:
    """A cell edge: a thin grey line, or none."""
    from pptx.oxml.xmlchemy import OxmlElement

    line = OxmlElement(tag)
    if drawn:
        line.set("w", "9525")
        solid = OxmlElement("a:solidFill")
        colour = OxmlElement("a:srgbClr")
        colour.set("val", BORDER_COLOUR)
        solid.append(colour)
        line.append(solid)
    else:
        line.set("w", "0")
        line.append(OxmlElement("a:noFill"))
    return line


def _ppt_edges(spec: TableSpec, cell: TableCell) -> dict[str, bool]:
    first_row, last_row = cell.row == 0, cell.row + cell.rowspan == spec.rows
    first_col, last_col = cell.col == 0, cell.col + cell.colspan == spec.cols
    if spec.borders == "all":
        return {"a:lnL": True, "a:lnR": True, "a:lnT": True, "a:lnB": True}
    if spec.borders == "horizontal":
        return {"a:lnL": False, "a:lnR": False, "a:lnT": True, "a:lnB": True}
    if spec.borders == "outer":
        return {
            "a:lnL": first_col,
            "a:lnR": last_col,
            "a:lnT": first_row,
            "a:lnB": last_row,
        }
    return {"a:lnL": False, "a:lnR": False, "a:lnT": False, "a:lnB": False}


def _ppt_borders(target: Any, edges: dict[str, bool]) -> None:
    """Set the cell's four edges; they come first in a:tcPr, before its fill."""
    from pptx.oxml.ns import qn

    properties = target._tc.get_or_add_tcPr()
    for tag in edges:
        for old in properties.findall(qn(tag)):
            properties.remove(old)
    for position, (tag, drawn) in enumerate(edges.items()):
        properties.insert(position, _ppt_line(tag, drawn))


def _ppt_table(slide: Any, spec: TableSpec, top: float) -> float:
    """Place the table at ``top`` (inches); returns where it is expected to end."""
    from pptx.enum.text import PP_ALIGN
    from pptx.util import Inches, Pt

    align = {"left": PP_ALIGN.LEFT, "center": PP_ALIGN.CENTER, "right": PP_ALIGN.RIGHT}
    widths = _fill_widths(spec.widths, _SLIDE_WIDTH)
    if all(w is None for w in spec.widths):
        widths = [_SLIDE_WIDTH / spec.cols] * spec.cols
    height = 0.4 * spec.rows
    shape = slide.shapes.add_table(
        spec.rows,
        spec.cols,
        Inches(_SLIDE_LEFT),
        Inches(top),
        Inches(sum(widths)),
        Inches(height),
    )
    table = shape.table
    for i, width in enumerate(widths):
        table.columns[i].width = Inches(width)
    table.first_row = spec.header
    table.horz_banding = False
    for cell in spec.cells:
        if cell.rowspan > 1 or cell.colspan > 1:
            table.cell(cell.row, cell.col).merge(
                table.cell(cell.row + cell.rowspan - 1, cell.col + cell.colspan - 1)
            )
    for cell in spec.cells:
        target = table.cell(cell.row, cell.col)
        target.text = cell.text
        header = spec.body_index(cell.row) < 0
        paragraph = target.text_frame.paragraphs[0]
        paragraph.alignment = align[_cell_align(spec, cell)]
        for run in paragraph.runs:
            run.font.size = Pt(_TABLE_FONT_PT)
            run.font.bold = header or cell.bold
            if cell.italic:
                run.font.italic = True
            colour = "FFFFFF" if header and not cell.shading else "000000"
            run.font.color.rgb = _ppt_rgb(colour)
        target.fill.solid()
        target.fill.fore_color.rgb = _ppt_rgb(_cell_fill(spec, cell) or "FFFFFF")
        _ppt_borders(target, _ppt_edges(spec, cell))
    return top + height


def _ppt_caption(slide: Any, text: str, top: float, alignment: str) -> None:
    from pptx.enum.text import PP_ALIGN
    from pptx.util import Inches, Pt

    box = slide.shapes.add_textbox(
        Inches(_SLIDE_LEFT),
        Inches(top),
        Inches(_SLIDE_WIDTH),
        Inches(_CAPTION_HEIGHT - 0.1),
    )
    box.text_frame.word_wrap = True
    box.text_frame.text = text
    paragraph = box.text_frame.paragraphs[0]
    paragraph.alignment = {
        "left": PP_ALIGN.LEFT,
        "center": PP_ALIGN.CENTER,
        "right": PP_ALIGN.RIGHT,
    }[alignment]
    for run in paragraph.runs:
        run.font.size = Pt(14)
        run.font.italic = True
        run.font.color.rgb = _ppt_rgb(_CAPTION_GREY)


def _ppt_figure(prs: Any, slide_def: dict[str, Any], figure: Figure) -> Any:
    """A slide with its title and the figure, sized to fit under it, and its caption."""
    from pptx.util import Inches

    slide = prs.slides.add_slide(prs.slide_layouts[5])  # Title Only
    top = 1.5
    title = slide.shapes.title
    if slide_def.get("title") and title is not None:
        title.text = str(slide_def["title"])
    elif title is not None:
        title._element.getparent().remove(title._element)
        top = 0.5
    room = _SLIDE_BOTTOM - top - (_CAPTION_HEIGHT if figure.caption else 0.0)
    width = min(figure.width, _SLIDE_WIDTH)
    height = width * figure.ratio
    if height > room:
        height = room
        width = height / figure.ratio
    left = (
        _SLIDE_LEFT
        + {
            "left": 0.0,
            "center": (_SLIDE_WIDTH - width) / 2,
            "right": _SLIDE_WIDTH - width,
        }[figure.alignment]
    )
    slide.shapes.add_picture(
        io.BytesIO(figure.png), Inches(left), Inches(top), Inches(width), Inches(height)
    )
    if figure.caption:
        _ppt_caption(slide, figure.caption, top + height + 0.05, figure.alignment)
    return slide


def _create_powerpoint(
    path: Path, tool_input: dict[str, Any], images: ImageResolver, parts: Parts
) -> str:
    from pptx import Presentation
    from pptx.util import Inches, Pt

    prs = Presentation()

    # Metadata
    if tool_input.get("title"):
        prs.core_properties.title = tool_input["title"]
    if tool_input.get("author"):
        prs.core_properties.author = tool_input["author"]

    for index, slide_def in enumerate(tool_input.get("slides", [])):
        layout_name = slide_def.get("layout", "content")

        if layout_name == "title":
            slide_layout = prs.slide_layouts[0]  # Title Slide
            slide = prs.slides.add_slide(slide_layout)
            if slide.shapes.title:
                slide.shapes.title.text = slide_def.get("title", "")
            if len(slide.placeholders) > 1:
                slide.placeholders[1].text = slide_def.get("subtitle", "")

        elif layout_name == "content":
            slide_layout = prs.slide_layouts[1]  # Title and Content
            slide = prs.slides.add_slide(slide_layout)
            if slide.shapes.title:
                slide.shapes.title.text = slide_def.get("title", "")
            if len(slide.placeholders) > 1:
                tf = slide.placeholders[1].text_frame
                tf.clear()
                for i, bullet in enumerate(slide_def.get("bullets", [])):
                    if i == 0:
                        tf.paragraphs[0].text = bullet
                    else:
                        p = tf.add_paragraph()
                        p.text = bullet

        elif layout_name == "two_column":
            slide_layout = prs.slide_layouts[3]  # Two Content
            slide = prs.slides.add_slide(slide_layout)
            if slide.shapes.title:
                slide.shapes.title.text = slide_def.get("title", "")
            # Left column
            if len(slide.placeholders) > 1:
                tf = slide.placeholders[1].text_frame
                tf.clear()
                for i, item in enumerate(slide_def.get("left_bullets", [])):
                    if i == 0:
                        tf.paragraphs[0].text = item
                    else:
                        tf.add_paragraph().text = item
            # Right column
            if len(slide.placeholders) > 2:
                tf = slide.placeholders[2].text_frame
                tf.clear()
                for i, item in enumerate(slide_def.get("right_bullets", [])):
                    if i == 0:
                        tf.paragraphs[0].text = item
                    else:
                        tf.add_paragraph().text = item

        elif layout_name == "table":
            slide_layout = prs.slide_layouts[5]  # Title Only
            slide = prs.slides.add_slide(slide_layout)
            # Add title as text box
            if slide_def.get("title"):
                txbox = slide.shapes.add_textbox(Inches(0.5), Inches(0.3), Inches(9), Inches(0.8))
                tf = txbox.text_frame
                tf.text = slide_def["title"]
                tf.paragraphs[0].font.size = Pt(24)
                tf.paragraphs[0].font.bold = True

            spec = parts.tables.get(index)
            if spec is not None:
                end = _ppt_table(slide, spec, 1.5)
                if spec.caption:
                    _ppt_caption(
                        slide,
                        spec.caption,
                        min(end + 0.1, _SLIDE_BOTTOM - 0.4),
                        "center",
                    )

        elif layout_name == "image":
            slide_layout = prs.slide_layouts[5]  # Title Only
            slide = prs.slides.add_slide(slide_layout)
            if slide_def.get("title"):
                txbox = slide.shapes.add_textbox(Inches(0.5), Inches(0.3), Inches(9), Inches(0.8))
                txbox.text_frame.text = slide_def["title"]
                txbox.text_frame.paragraphs[0].font.size = Pt(24)
                txbox.text_frame.paragraphs[0].font.bold = True
            img_path = images(slide_def.get("image_path", ""))
            if img_path:
                slide.shapes.add_picture(img_path, Inches(1), Inches(1.5), Inches(8))

        elif layout_name in _ARTEFACT_KINDS:
            slide = _ppt_figure(prs, slide_def, parts.figures[index])

        elif layout_name == "blank":
            slide_layout = prs.slide_layouts[6]  # Blank
            slide = prs.slides.add_slide(slide_layout)

        # Speaker notes
        if slide_def.get("notes"):
            slide.notes_slide.notes_text_frame.text = slide_def["notes"]

    prs.save(str(path))
    return f" ({len(tool_input.get('slides', []))} slides)"


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------


def _pdf_table(spec: TableSpec, text_width: float) -> list[Any]:
    """The table's flowables: its caption, then the table."""
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import Paragraph, Table, TableStyle

    grid = [["" for _ in range(spec.cols)] for _ in range(spec.rows)]
    for cell in spec.cells:
        grid[cell.row][cell.col] = cell.text
    widths = None
    if any(w is not None for w in spec.widths):
        widths = [w * inch for w in _fill_widths(spec.widths, text_width)]
    table = Table(grid, colWidths=widths, repeatRows=1 if spec.header else 0)
    grey = colors.HexColor(f"#{BORDER_COLOUR}")
    style: list[tuple[Any, ...]] = [
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]
    if spec.borders == "all":
        style.append(("GRID", (0, 0), (-1, -1), 0.5, grey))
    elif spec.borders == "horizontal":
        style.append(("LINEABOVE", (0, 0), (-1, 0), 0.5, grey))
        style.append(("LINEBELOW", (0, 0), (-1, -1), 0.5, grey))
    elif spec.borders == "outer":
        style.append(("BOX", (0, 0), (-1, -1), 0.5, grey))
    fonts = {
        (False, False): "Helvetica",
        (True, False): "Helvetica-Bold",
        (False, True): "Helvetica-Oblique",
        (True, True): "Helvetica-BoldOblique",
    }
    for cell in spec.cells:
        at = (cell.col, cell.row)
        end = (cell.col + cell.colspan - 1, cell.row + cell.rowspan - 1)
        if end != at:
            style.append(("SPAN", at, end))
        header = spec.body_index(cell.row) < 0
        style.append(("ALIGN", at, end, _cell_align(spec, cell).upper()))
        style.append(("FONTNAME", at, end, fonts[(header or cell.bold, cell.italic)]))
        fill = _cell_fill(spec, cell)
        if fill:
            style.append(("BACKGROUND", at, end, colors.HexColor(f"#{fill}")))
        if header and not cell.shading:
            style.append(("TEXTCOLOR", at, end, colors.white))
    table.setStyle(TableStyle(style))
    flowables: list[Any] = []
    if spec.caption:
        caption_style = ParagraphStyle(
            "table-caption",
            parent=getSampleStyleSheet()["Italic"],
            fontSize=9,
            spaceAfter=4,
        )
        flowables.append(Paragraph(escape(spec.caption), caption_style))
    flowables.append(table)
    return flowables


def _pdf_figure(figure: Figure) -> list[Any]:
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import Image, Paragraph, Spacer

    image = Image(
        io.BytesIO(figure.png),
        width=figure.width * inch,
        height=figure.width * figure.ratio * inch,
    )
    image.hAlign = figure.alignment.upper()
    flowables: list[Any] = [image]
    if figure.caption:
        caption_style = ParagraphStyle(
            "figure-caption",
            parent=getSampleStyleSheet()["Italic"],
            fontSize=9,
            alignment={"left": 0, "center": 1, "right": 2}[figure.alignment],
            spaceBefore=4,
        )
        flowables.append(Paragraph(escape(figure.caption), caption_style))
    flowables.append(Spacer(1, 8))
    return flowables


def _create_pdf(path: Path, tool_input: dict[str, Any], images: ImageResolver, parts: Parts) -> str:
    from reportlab.lib.pagesizes import A4, letter
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import (
        Image,
        PageBreak,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
    )

    page_size = A4 if tool_input.get("page_size", "A4") == "A4" else letter
    doc_title = tool_input.get("title", "")
    doc_author = tool_input.get("author", "")

    doc = SimpleDocTemplate(
        str(path),
        pagesize=page_size,
        title=doc_title,
        author=doc_author,
        topMargin=0.75 * inch,
        bottomMargin=0.75 * inch,
        leftMargin=0.75 * inch,
        rightMargin=0.75 * inch,
    )

    styles = getSampleStyleSheet()

    # Custom styles for different heading levels
    heading_styles = {
        1: ParagraphStyle("H1", parent=styles["Heading1"], fontSize=18, spaceAfter=12),
        2: ParagraphStyle("H2", parent=styles["Heading2"], fontSize=15, spaceAfter=10),
        3: ParagraphStyle("H3", parent=styles["Heading3"], fontSize=12, spaceAfter=8),
        4: ParagraphStyle("H4", parent=styles["Heading4"], fontSize=11, spaceAfter=6),
    }

    align_map = {"left": 0, "center": 1, "right": 2}

    flowables = []

    for index, block in enumerate(tool_input.get("content", [])):
        block_type = block.get("type", "")

        if block_type == "heading":
            level = min(max(block.get("level", 1), 1), 4)
            style = heading_styles.get(level, heading_styles[1])
            text = block.get("text", "")
            if block.get("colour"):
                text = f'<font color="{block["colour"]}">{text}</font>'
            flowables.append(Paragraph(text, style))

        elif block_type == "paragraph":
            style = ParagraphStyle("custom", parent=styles["Normal"], fontSize=10)
            if block.get("font_size"):
                style.fontSize = block["font_size"]
            if block.get("alignment"):
                style.alignment = align_map.get(block["alignment"], 0)

            text = block.get("text", "")
            if block.get("bold"):
                text = f"<b>{text}</b>"
            if block.get("italic"):
                text = f"<i>{text}</i>"
            if block.get("colour"):
                text = f'<font color="{block["colour"]}">{text}</font>'
            flowables.append(Paragraph(text, style))

        elif block_type == "table":
            spec = parts.tables.get(index)
            if spec is not None:
                flowables.extend(_pdf_table(spec, page_size[0] / inch - 1.5))

        elif block_type == "list":
            items = block.get("items", [])
            for i, item in enumerate(items):
                prefix = f"{i + 1}. " if block.get("ordered") else "\u2022 "
                bullet_style = ParagraphStyle(
                    "bullet",
                    parent=styles["Normal"],
                    fontSize=10,
                    leftIndent=20,
                    firstLineIndent=-12,
                )
                flowables.append(Paragraph(f"{prefix}{item}", bullet_style))

        elif block_type == "image":
            img_path = images(block.get("image_path", ""))
            if img_path:
                width = block.get("width", 5) * inch
                flowables.append(Image(img_path, width=width))

        elif block_type in _ARTEFACT_KINDS:
            flowables.extend(_pdf_figure(parts.figures[index]))

        elif block_type == "page_break":
            flowables.append(PageBreak())

        elif block_type == "spacer":
            height = block.get("height", 12)
            flowables.append(Spacer(1, height))

    if not flowables:
        flowables.append(Paragraph("(Empty document)", styles["Normal"]))

    doc.build(flowables)
    return ""
