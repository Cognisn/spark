"""The chart API: what the page draws for a stored chart or diagram, and its data.

* ``GET /charts/api/{file_id}`` answers a chart's ECharts option, built on the server
  by :mod:`spark.charts.build` for the asked theme (``?theme=light`` or ``dark``;
  ``&export=1`` adds the title and background for a saved image), or a diagram's
  Mermaid source. The page never draws anything the model wrote as code: it draws
  this option.
* ``GET /charts/api/{file_id}/data.csv`` answers a chart's data snapshot as CSV, with
  no cell that a spreadsheet would run as a formula. Each download is audited
  (``spark.file.downloaded``) in server mode.
* ``POST /charts/api/{file_id}/drawn`` takes the page's report of drawing a diagram,
  once per file per page load: ``{"conversation_id", "status": "drawn" | "failed",
  "error"}``. It is kept (:mod:`spark.charts.draw_reports`) so the conversation's next
  turn tells the model about a diagram Mermaid could not draw. Only a diagram of the
  named conversation, reported by someone who may read it, is accepted (404 otherwise);
  the answer is 204 with no body, and neither the error nor the source is echoed.
* ``GET``, ``PUT`` and ``DELETE /charts/api/{file_id}/layout``: the caller's own saved
  layout of a network chart (a graph series with the force layout; CL1 to CL3), as
  ``{"layout": {"locked", "positions"} | null}``. ``PUT`` keeps the lock and each node's
  normalised position (:mod:`spark.charts.layout` checks it; only the chart's own nodes
  are kept; a body over :data:`spark.charts.layout.MAX_BODY_BYTES` answers 413), and
  ``DELETE`` resets it (204). Each user, and each member of a shared conversation, keeps
  their own (:mod:`spark.database.chart_layouts`); a chart the caller may not read, or a
  file that is not a network chart, answers 404. A chart's view carries the caller's
  layout of a network chart (``layout``, with ``arrangeable``) so the page draws it from
  the start. Saving a layout is not audited (it is view state; decision 427).

A file is reached as the document preview reaches one: one of the caller's own files,
or a file of a conversation they may read, and then only through that conversation's
access decision (:func:`spark.web.scope.conversation_access`). Anything else, and any
file that is not a chart or a diagram, answers 404. A stored file that no longer
passes the checks answers 422 and is not drawn.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Final
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from spark import files as files_pkg
from spark.charts import draw_reports
from spark.charts.artefact import Chart, Diagram, csv_bytes, payload, read_artefact
from spark.charts.layout import MAX_BODY_BYTES, LayoutRefused, graph_nodes, parse_layout
from spark.charts.theme import theme_named
from spark.charts.validate import ChartRefused
from spark.database import chart_layouts
from spark.database import files as files_db
from spark.database.scope import Capability
from spark.db.engine import Row
from spark.files.area import FileAreaNotConfigured
from spark.files.paths import PathRefused
from spark.identity import audit
from spark.identity.access import current_user_guid
from spark.preview.service import safe_name
from spark.web.db import database
from spark.web.scope import ConversationAccess, conversation_access, not_found

__all__ = ["ARTEFACT_KINDS", "router"]

router = APIRouter(prefix="/charts")

ARTEFACT_KINDS: Final = frozenset({"chart", "diagram"})
_HEADERS: Final = {
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


async def _readable(request: Request, file_id: int) -> Row | Response:
    """The caller's own chart or diagram, or one of a conversation they may read."""
    user = current_user_guid(request)
    row = await files_db.get_readable_file(database(request), user, file_id)
    if row is None or row["kind"] not in ARTEFACT_KINDS:
        return not_found()
    return row


async def _load(row: Row) -> Chart | Diagram | Response:
    """The stored chart or diagram, checked again before anything is drawn."""
    try:
        store = files_pkg.file_store()
        raw = await asyncio.to_thread(_read, store, str(row["user_guid"]), str(row["storage_key"]))
    except FileAreaNotConfigured as exc:
        return JSONResponse({"error": f"File storage is not available: {exc}."}, status_code=503)
    except (FileNotFoundError, PathRefused):
        return not_found()
    try:
        return read_artefact(raw)
    except ChartRefused as exc:
        return JSONResponse({"error": f"This chart cannot be drawn: {exc}"}, status_code=422)


def _read(store: Any, owner: str, key: str) -> bytes:
    with store.open(owner, key) as handle:
        data: bytes = handle.read()
    return data


@router.get("/api/{file_id}")
async def chart_view(request: Request, file_id: int) -> Response:
    """What the page draws: a chart's option for the theme, or a diagram's source."""
    row = await _readable(request, file_id)
    if isinstance(row, Response):
        return row
    if row["conversation_id"] is not None:
        access = await conversation_access(request, int(row["conversation_id"]), Capability.READ)
        if not isinstance(access, ConversationAccess):
            return access
    artefact = await _load(row)
    if isinstance(artefact, Response):
        return artefact
    theme = theme_named(request.query_params.get("theme"))
    export = request.query_params.get("export") in ("1", "true")
    body = payload(artefact, theme, export=export)
    body["file_id"] = int(row["id"])
    nodes = graph_nodes(body["option"]) if body["kind"] == "chart" else None
    if nodes is not None:
        user = current_user_guid(request)
        saved = await chart_layouts.get_layout(database(request), user, file_id)
        body["arrangeable"] = True
        body["layout"] = saved.keeping(nodes).as_json() if saved is not None else None
    return JSONResponse(body, headers=dict(_HEADERS))


@router.get("/api/{file_id}/data.csv")
async def chart_data(request: Request, file_id: int) -> Response:
    """A chart's data snapshot as CSV, for Download data."""
    row = await _readable(request, file_id)
    if isinstance(row, Response):
        return row
    if row["conversation_id"] is not None:
        access = await conversation_access(request, int(row["conversation_id"]), Capability.READ)
        if not isinstance(access, ConversationAccess):
            return access
    artefact = await _load(row)
    if isinstance(artefact, Response):
        return artefact
    if not isinstance(artefact, Chart):
        return not_found()
    data = csv_bytes(artefact)
    await audit.emit_request(
        request,
        audit.FILE_DOWNLOADED,
        resource_type="file",
        resource_id=str(file_id),
        details={
            "size_bytes": len(data),
            "conversation_id": row["conversation_id"],
            "disposition": "chart_data",
        },
    )
    name = f"{safe_name(artefact.title)}.csv"
    ascii_name = "".join(c if 32 <= ord(c) < 127 and c not in '"\\' else "_" for c in name)
    return Response(
        data,
        media_type="text/csv; charset=utf-8",
        headers={
            **_HEADERS,
            "Content-Disposition": (
                f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"
            ),
            "Content-Security-Policy": "sandbox; default-src 'none'",
        },
    )


_OUTCOMES: Final = frozenset({"drawn", "failed"})


@router.post("/api/{file_id}/drawn")
async def diagram_drawn(request: Request, file_id: int) -> Response:
    """The page drew (or could not draw) a diagram of a conversation the caller may read."""
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        return JSONResponse({"error": "A JSON object is required."}, status_code=400)
    conversation = body.get("conversation_id")
    status = body.get("status")
    error = body.get("error", "")
    if (
        isinstance(conversation, bool)
        or not isinstance(conversation, int)
        or status not in _OUTCOMES
        or not isinstance(error, str)
    ):
        return JSONResponse(
            {"error": "conversation_id, status (drawn or failed) and error are required."},
            status_code=400,
        )
    row = await _readable(request, file_id)
    if isinstance(row, Response):
        return row
    if row["kind"] != "diagram" or row["conversation_id"] is None:
        return not_found()
    if int(row["conversation_id"]) != conversation:
        return not_found()
    access = await conversation_access(request, conversation, Capability.READ)
    if not isinstance(access, ConversationAccess):
        return access
    draw_reports.record(conversation, file_id, str(row["title"]), status == "drawn", error)
    return Response(status_code=204, headers=dict(_HEADERS))


async def _network(request: Request, file_id: int) -> list[str] | Response:
    """The node names of a network chart the caller may read, or the answer to give."""
    row = await _readable(request, file_id)
    if isinstance(row, Response):
        return row
    if row["kind"] != "chart":
        return not_found()
    if row["conversation_id"] is not None:
        access = await conversation_access(request, int(row["conversation_id"]), Capability.READ)
        if not isinstance(access, ConversationAccess):
            return access
    artefact = await _load(row)
    if isinstance(artefact, Response):
        return artefact
    if not isinstance(artefact, Chart):
        return not_found()
    nodes = graph_nodes(payload(artefact, theme_named(None))["option"])
    if nodes is None:
        return not_found()
    return nodes


def _refused(message: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status, headers=dict(_HEADERS))


@router.get("/api/{file_id}/layout")
async def get_chart_layout(request: Request, file_id: int) -> Response:
    """The caller's own saved layout of a network chart, or none."""
    nodes = await _network(request, file_id)
    if isinstance(nodes, Response):
        return nodes
    saved = await chart_layouts.get_layout(database(request), current_user_guid(request), file_id)
    layout = saved.keeping(nodes).as_json() if saved is not None else None
    return JSONResponse({"layout": layout}, headers=dict(_HEADERS))


@router.put("/api/{file_id}/layout")
async def save_chart_layout(request: Request, file_id: int) -> Response:
    """Keep the caller's layout of a network chart (the lock and node positions)."""
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        return _refused("The layout is too large.", 413)
    nodes = await _network(request, file_id)
    if isinstance(nodes, Response):
        return nodes
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        return _refused("The layout is too large.", 413)
    try:
        body = json.loads(raw)
    except ValueError:
        return _refused("A JSON object is required.")
    try:
        layout = parse_layout(body).keeping(nodes)
    except LayoutRefused as exc:
        return _refused(str(exc))
    user = current_user_guid(request)
    if not await chart_layouts.save_layout(database(request), user, file_id, layout):
        return not_found()
    return JSONResponse({"layout": layout.as_json()}, headers=dict(_HEADERS))


@router.delete("/api/{file_id}/layout")
async def reset_chart_layout(request: Request, file_id: int) -> Response:
    """Reset the caller's layout of a network chart (the chart is drawn as made)."""
    nodes = await _network(request, file_id)
    if isinstance(nodes, Response):
        return nodes
    await chart_layouts.delete_layout(database(request), current_user_guid(request), file_id)
    return Response(status_code=204, headers=dict(_HEADERS))
