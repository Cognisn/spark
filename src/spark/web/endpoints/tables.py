"""The table API: a page of a stored table, and its downloads (TB2, TB5).

* ``GET /tables/api/{file_id}/page`` answers one page of the table: its shown columns
  and the rows of the page, sorted and filtered on the server over every row
  (:mod:`spark.tables.view` for the query). The snapshot stays on the server; hidden
  columns never reach the page.
* ``GET /tables/api/{file_id}/export?format=csv|xlsx&view=current|all&hidden=0|1``
  answers the current view (the same query, every page) or all rows, as CSV or Excel
  (:mod:`spark.tables.export`), named from the title, hidden columns only with
  ``hidden=1``. No cell is a formula. Each download is audited (``spark.file.downloaded``)
  in server mode.

A table is reached as a chart is: one of the caller's own files, or a file of a
conversation they may read, and then only through that conversation's access decision
(:func:`spark.web.scope.conversation_access`). Anything else, and any file that is not
a table, answers 404. A stored table that no longer passes the checks answers 422 and
is not drawn; a query outside the rules answers 400 with what is allowed.
"""

from __future__ import annotations

import asyncio
from typing import Any, Final
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from spark import files as files_pkg
from spark.database import files as files_db
from spark.database.scope import Capability
from spark.db.engine import Row
from spark.files.area import FileAreaNotConfigured
from spark.files.paths import PathRefused
from spark.identity import audit
from spark.identity.access import current_user_guid
from spark.tables.artefact import StoredTable, read_artefact
from spark.tables.export import CSV_MIME, XLSX_MIME, csv_bytes, export_name, xlsx_bytes
from spark.tables.validate import TableRefused
from spark.tables.view import ViewRefused, matching, page_payload, parse_query
from spark.web.db import database
from spark.web.scope import ConversationAccess, conversation_access, not_found

__all__ = ["TABLE_KIND", "router"]

router = APIRouter(prefix="/tables")

TABLE_KIND: Final = "table"
_HEADERS: Final = {
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


async def _readable(request: Request, file_id: int) -> Row | Response:
    """The caller's own table, or a table of a conversation they may read (asked next)."""
    user = current_user_guid(request)
    row = await files_db.get_readable_file(database(request), user, file_id)
    if row is None or row["kind"] != TABLE_KIND:
        return not_found()
    return row


def _read(store: Any, owner: str, key: str) -> bytes:
    with store.open(owner, key) as handle:
        data: bytes = handle.read()
    return data


async def _load(row: Row) -> tuple[Row, StoredTable] | Response:
    """The stored table, checked again before anything is drawn."""
    try:
        store = files_pkg.file_store()
        raw = await asyncio.to_thread(_read, store, str(row["user_guid"]), str(row["storage_key"]))
    except FileAreaNotConfigured as exc:
        return JSONResponse({"error": f"File storage is not available: {exc}."}, status_code=503)
    except (FileNotFoundError, PathRefused):
        return not_found()
    try:
        table = await asyncio.to_thread(read_artefact, raw)
    except TableRefused as exc:
        return JSONResponse({"error": f"This table cannot be drawn: {exc}"}, status_code=422)
    return row, table


def _refused(message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=400, headers=dict(_HEADERS))


@router.get("/api/{file_id}/page")
async def table_page(request: Request, file_id: int) -> Response:
    """One page of the table, sorted and filtered over every row."""
    row = await _readable(request, file_id)
    if isinstance(row, Response):
        return row
    if row["conversation_id"] is not None:
        access = await conversation_access(request, int(row["conversation_id"]), Capability.READ)
        if not isinstance(access, ConversationAccess):
            return access
    loaded = await _load(row)
    if isinstance(loaded, Response):
        return loaded
    _, table = loaded
    try:
        query = parse_query(table, dict(request.query_params))
    except ViewRefused as exc:
        return _refused(str(exc))
    body = await asyncio.to_thread(page_payload, table, query)
    body["file_id"] = file_id
    return JSONResponse(body, headers=dict(_HEADERS))


@router.get("/api/{file_id}/export")
async def table_export(request: Request, file_id: int) -> Response:
    """The current view or all rows, as CSV or Excel."""
    row = await _readable(request, file_id)
    if isinstance(row, Response):
        return row
    if row["conversation_id"] is not None:
        access = await conversation_access(request, int(row["conversation_id"]), Capability.READ)
        if not isinstance(access, ConversationAccess):
            return access
    loaded = await _load(row)
    if isinstance(loaded, Response):
        return loaded
    row, table = loaded
    params = dict(request.query_params)
    fmt = params.get("format") or "csv"
    view = params.get("view") or "all"
    hidden = params.get("hidden") or "0"
    if fmt not in ("csv", "xlsx"):
        return _refused("format is csv or xlsx.")
    if view not in ("current", "all"):
        return _refused("view is current or all.")
    if hidden not in ("0", "1"):
        return _refused("hidden is 0 or 1.")
    try:
        query = parse_query(table, params) if view == "current" else None
    except ViewRefused as exc:
        return _refused(str(exc))
    indices = matching(table, query) if query is not None else list(range(len(table.rows)))
    build = csv_bytes if fmt == "csv" else xlsx_bytes
    data = await asyncio.to_thread(build, table, indices, include_hidden=hidden == "1")
    await audit.emit_request(
        request,
        audit.FILE_DOWNLOADED,
        resource_type="file",
        resource_id=str(file_id),
        details={
            "size_bytes": len(data),
            "conversation_id": row["conversation_id"],
            "disposition": f"table_{fmt}",
        },
    )
    name = export_name(table.title, fmt)
    ascii_name = "".join(c if 32 <= ord(c) < 127 and c not in '"\\' else "_" for c in name)
    return Response(
        data,
        media_type=CSV_MIME if fmt == "csv" else XLSX_MIME,
        headers={
            **_HEADERS,
            "Content-Disposition": (
                f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"
            ),
            "Content-Security-Policy": "sandbox; default-src 'none'",
        },
    )
