"""The table API: a page of a stored table, its downloads, and its buttons (TB2 to TB12).

* ``GET /tables/api/{file_id}/page`` answers one page of the table: its shown columns
  and the rows of the page, sorted and filtered on the server over every row
  (:mod:`spark.tables.view` for the query). The snapshot stays on the server; hidden
  columns never reach the page. A buttons cell answers the row's buttons as the viewer
  sees them (id, kind, label, class, whether they may use it and why not, and the hover
  detail), and a table with table-level buttons answers those too
  (``table_buttons``); the saved calls never leave the server.
* ``GET /tables/api/{file_id}/rows?rows=3,7&fresh=0|1`` answers the toggle states of
  the given rows' buttons, read as the viewer (the rows on screen only, TB5 and TB9),
  and each tags column a buttons column refreshes (``tags_column``) with the list the
  toggles read. ``fresh=1`` reads again now (after a click), for at most
  :data:`FRESH_ROWS` rows.
* ``POST /tables/api/{file_id}/bulk`` runs a table-level button (TB8) over the rows the
  person chose: ``{"button": index, "scope": "selected", "rows": [row ids]}``,
  ``{"button": index, "scope": "view", "query": {"sort", "dir", "filters"}}`` or
  ``{"button": index, "scope": "all"}``. The call is made from the stored button and the
  rows' values, checked again for the person clicking through the buttons validator,
  and run as them through the buttons' click logic. A write over more than one item
  answers ``confirm`` with the count and the saved button to confirm through
  ``POST /buttons/api/{button_id}/click`` with the token.
* ``GET /tables/api/{file_id}/export?format=csv|xlsx&view=current|all&hidden=0|1``
  answers the current view (the same query, every page) or all rows, as CSV or Excel
  (:mod:`spark.tables.export`), named from the title, hidden columns only with
  ``hidden=1``. Buttons columns are left out, unless the definition asks for their
  state as text, read as the person downloading. No cell is a formula. Each download is
  audited (``spark.file.downloaded``) in server mode.

A row id is the row's position in this table's snapshot (``row`` in a page); one
outside the snapshot answers 400, and a row's buttons are only ever those saved in
that row's cell of this table's own button set.

A table is reached as a chart is: one of the caller's own files, or a file of a
conversation they may read, and then only through that conversation's access decision
(:func:`spark.web.scope.conversation_access`), checked on every request, so a member
removed from the conversation is refused at once. Anything else, and any file that is
not a table, answers 404. A stored table that no longer passes the checks answers 422
and is not drawn; a query outside the rules answers 400 with what is allowed. Clicks on
a row's buttons go to the buttons API (:mod:`spark.web.endpoints.buttons`).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterable, Sequence
from typing import Any, Final
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from spark import files as files_pkg
from spark.buttons import classes, clicks, store
from spark.buttons.clicks import Clicker, Outcome
from spark.buttons.definition import ButtonRefused, ButtonSetSpec
from spark.buttons.runner import ManagerRunner
from spark.buttons.store import StoredButton
from spark.database import files as files_db
from spark.database.scope import Capability, NotOwned
from spark.db.engine import Row
from spark.files.area import FileAreaNotConfigured
from spark.files.paths import PathRefused
from spark.identity import audit
from spark.identity.access import current_user_guid, request_permissions
from spark.tables import buttons as tb
from spark.tables.artefact import StoredTable, read_artefact
from spark.tables.export import CSV_MIME, XLSX_MIME, csv_bytes, export_name, xlsx_bytes
from spark.tables.schema import LIMITS
from spark.tables.validate import TableRefused
from spark.tables.view import ViewRefused, matching, page_payload, parse_query
from spark.web.db import database
from spark.web.scope import ConversationAccess, conversation_access, not_found

__all__ = ["FRESH_ROWS", "TABLE_KIND", "router"]

router = APIRouter(prefix="/tables")

TABLE_KIND: Final = "table"
#: The most rows one request may ask to read again now.
FRESH_ROWS: Final = 10
_HEADERS: Final = {
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
_BULK_FIELDS: Final = frozenset({"button", "scope", "rows", "query"})
_QUERY_FIELDS: Final = frozenset({"sort", "dir", "filters"})


async def _readable(request: Request, file_id: int) -> Row | Response:
    """The caller's own table, or a table of a conversation they may read (asked next)."""
    user = current_user_guid(request)
    row = await files_db.get_readable_file(database(request), user, file_id)
    if row is None or row["kind"] != TABLE_KIND:
        return not_found()
    return row


def _read(store_: Any, owner: str, key: str) -> bytes:
    with store_.open(owner, key) as handle:
        data: bytes = handle.read()
    return data


async def _load(row: Row) -> tuple[Row, StoredTable] | Response:
    """The stored table, checked again before anything is drawn."""
    try:
        area = files_pkg.file_store()
        raw = await asyncio.to_thread(_read, area, str(row["user_guid"]), str(row["storage_key"]))
    except FileAreaNotConfigured as exc:
        return JSONResponse({"error": f"File storage is not available: {exc}."}, status_code=503)
    except (FileNotFoundError, PathRefused):
        return not_found()
    try:
        table = await asyncio.to_thread(read_artefact, raw)
    except TableRefused as exc:
        return JSONResponse({"error": f"This table cannot be drawn: {exc}"}, status_code=422)
    return row, table


async def _open(
    request: Request, file_id: int
) -> tuple[Row, StoredTable, ConversationAccess | None] | Response:
    """The table and the caller's access to its conversation (None: their own table
    outside a conversation), or the response to return."""
    row = await _readable(request, file_id)
    if isinstance(row, Response):
        return row
    access: ConversationAccess | None = None
    if row["conversation_id"] is not None:
        found = await conversation_access(request, int(row["conversation_id"]), Capability.READ)
        if not isinstance(found, ConversationAccess):
            return found
        access = found
    loaded = await _load(row)
    if isinstance(loaded, Response):
        return loaded
    return loaded[0], loaded[1], access


def _refused(message: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status, headers=dict(_HEADERS))


# -- Buttons --------------------------------------------------------------------------


def _runner(request: Request) -> ManagerRunner | None:
    manager = getattr(request.app.state, "conversation_manager", None)
    return ManagerRunner(manager) if manager is not None else None


def _conversation_id(access: ConversationAccess) -> int:
    return int(access.conversation["id"])


def _clicker(request: Request, access: ConversationAccess) -> Clicker:
    return Clicker(access.user_guid, request_permissions(request), access.role)


async def _viewer(
    request: Request,
    access: ConversationAccess,
    table: StoredTable,
    saved: Iterable[StoredButton],
) -> tb.Viewer:
    names = {c.tool for b in saved for c in b.spec.calls()}
    names |= {str(t["call"]["tool"]) for t in table.table_buttons}
    return await tb.viewer(
        database(request),
        _runner(request),
        _clicker(request, access),
        _conversation_id(access),
        classes.policy(),
        names,
    )


def _row_buttons(
    table: StoredTable, index: int, saved: dict[str, StoredButton]
) -> dict[str, list[StoredButton]]:
    """A row's saved buttons by buttons column key: only ids of the table's own set."""
    row = table.rows[index]
    out: dict[str, list[StoredButton]] = {}
    for column in table.button_columns:
        ids = row[table.position(column.key)] or []
        out[column.key] = [saved[i] for i in ids if i in saved]
    return out


async def _draw_buttons(
    request: Request, table: StoredTable, access: ConversationAccess | None, body: dict[str, Any]
) -> None:
    """Put the viewer's buttons in the page's buttons cells, and the table buttons."""
    shown = [c for c in table.columns if not c.hidden]
    places = [n for n, c in enumerate(shown) if c.type == "buttons"]
    if not places and not table.table_buttons:
        return
    if access is None:
        for page_row in body["rows"]:
            for place in places:
                page_row["cells"][place] = []
        body["table_buttons"] = []
        return
    saved = await tb.set_buttons(database(request), table, _conversation_id(access))
    on_page = {r["row"]: _row_buttons(table, int(r["row"]), saved) for r in body["rows"]}
    who = await _viewer(
        request, access, table, (b for row in on_page.values() for bs in row.values() for b in bs)
    )
    for page_row in body["rows"]:
        buttons = on_page[page_row["row"]]
        for place in places:
            page_row["cells"][place] = [
                tb.button_view(b, who) for b in buttons.get(shown[place].key, [])
            ]
    body["table_buttons"] = [
        tb.table_button_view(table, n, who, int(body["matched"]), len(table.rows))
        for n in range(len(table.table_buttons))
    ]


def _rows_param(table: StoredTable, raw: str | None, most: int) -> list[int] | JSONResponse:
    """Row ids from ``3,7``: each a row of this table's snapshot, at most ``most``."""
    parts = [p for p in (raw or "").split(",") if p != ""]
    if not parts:
        return _refused("rows names the rows: their ids, separated by commas.")
    if len(parts) > most:
        return _refused(f"rows names at most {most} rows.")
    found: list[int] = []
    for part in parts:
        if not part.isdigit() or int(part) >= len(table.rows):
            return _refused(f"{part[:12]} is not a row of this table.")
        if int(part) not in found:
            found.append(int(part))
    return found


async def _states(
    request: Request,
    table: StoredTable,
    access: ConversationAccess,
    rows: Sequence[int],
    *,
    fresh: bool,
) -> tuple[dict[int, dict[str, list[StoredButton]]], dict[str, tuple[str, list[Any] | None]]]:
    saved = await tb.set_buttons(database(request), table, _conversation_id(access))
    by_row = {index: _row_buttons(table, index, saved) for index in rows}
    buttons = [b for row in by_row.values() for bs in row.values() for b in bs]
    who = await _viewer(request, access, table, buttons)
    states = await tb.read_states(_runner(request), who, buttons, fresh=fresh)
    return by_row, states


@router.get("/api/{file_id}/rows")
async def table_rows(request: Request, file_id: int) -> Response:
    """The toggle states of the given rows' buttons, as the viewer, and the tags columns
    they refresh."""
    opened = await _open(request, file_id)
    if isinstance(opened, Response):
        return opened
    _, table, access = opened
    fresh = request.query_params.get("fresh") or "0"
    if fresh not in ("0", "1"):
        return _refused("fresh is 0 or 1.")
    most = FRESH_ROWS if fresh == "1" else LIMITS.page_size_max
    rows = _rows_param(table, request.query_params.get("rows"), most)
    if isinstance(rows, JSONResponse):
        return rows
    if access is None or not table.button_columns:
        return JSONResponse(
            {"file_id": file_id, "rows": [{"row": r, "states": {}, "tags": {}} for r in rows]},
            headers=dict(_HEADERS),
        )
    by_row, states = await _states(request, table, access, rows, fresh=fresh == "1")
    tag_keys = {
        c.key: next(t.key for t in table.columns if t.name == c.tags_column)
        for c in table.button_columns
        if c.tags_column is not None
    }
    out = []
    for index in rows:
        row_states: dict[str, str] = {}
        tags: dict[str, list[str]] = {}
        for key, buttons in by_row[index].items():
            for button in buttons:
                if button.id not in states:
                    continue
                state, found = states[button.id]
                row_states[button.id] = state
                listed = tb.tags_cell(found)
                if key in tag_keys and listed is not None and tag_keys[key] not in tags:
                    tags[tag_keys[key]] = listed
        out.append({"row": index, "states": row_states, "tags": tags})
    return JSONResponse({"file_id": file_id, "rows": out}, headers=dict(_HEADERS))


async def _bulk_rows(
    table: StoredTable, scope: str, data: dict[str, Any]
) -> list[int] | JSONResponse:
    if scope == "all":
        return list(range(len(table.rows)))
    if scope == "view":
        query = data.get("query") or {}
        if not isinstance(query, dict) or set(query) - _QUERY_FIELDS:
            return _refused("query holds only sort, dir and filters.")
        params = {k: v if isinstance(v, str) else json.dumps(v) for k, v in query.items()}
        try:
            return matching(table, parse_query(table, params))
        except ViewRefused as exc:
            return _refused(str(exc))
    rows = data.get("rows")
    if (
        not isinstance(rows, list)
        or not rows
        or not all(isinstance(r, int) and not isinstance(r, bool) for r in rows)
    ):
        return _refused("rows is the list of the row ids chosen.")
    for row in rows:
        if not 0 <= row < len(table.rows):
            return _refused(f"{row} is not a row of this table.")
    return list(dict.fromkeys(rows))


async def _audit_click(
    request: Request, button: StoredButton, outcome: Outcome, file_id: int
) -> None:
    details = {
        "conversation_id": button.conversation_id,
        "set_id": button.set_id,
        "kind": button.spec.kind,
        "tool": button.spec.tool,
        "status": outcome.status,
        "count": button.spec.count,
        "table": file_id,
    }
    if outcome.status == "refused":
        await audit.emit_request(
            request,
            audit.BUTTON_REFUSED,
            "failure",
            resource_type="button",
            resource_id=button.id,
            details={**details, "reason": outcome.message[:200]},
        )
    elif outcome.status in ("done", "failed"):
        await audit.emit_request(
            request,
            audit.BUTTON_CLICKED,
            "success" if outcome.status == "done" else "failure",
            resource_type="button",
            resource_id=button.id,
            details={**details, "class": outcome.summary.get("class")},
        )


@router.post("/api/{file_id}/bulk")
async def table_bulk(request: Request, file_id: int) -> Response:
    """Run a table-level button over the rows chosen, as the person clicking."""
    try:
        data = await request.json()
    except ValueError:
        data = None
    if not isinstance(data, dict) or set(data) - _BULK_FIELDS:
        return _refused(
            "A table button names the button, the scope and the rows, and nothing else."
        )
    opened = await _open(request, file_id)
    if isinstance(opened, Response):
        return opened
    _, table, access = opened
    index = data.get("button")
    if (
        access is None
        or not isinstance(index, int)
        or isinstance(index, bool)
        or not 0 <= index < len(table.table_buttons)
    ):
        return not_found("Button not found")
    scope = data.get("scope")
    if scope not in table.table_buttons[index]["scopes"]:
        scopes = ", ".join(table.table_buttons[index]["scopes"])
        return _refused(f"This button acts on: {scopes}.")
    rows = await _bulk_rows(table, str(scope), data)
    if isinstance(rows, JSONResponse):
        return rows
    if len(rows) > LIMITS.bulk_rows:
        return _refused(
            f"A table button acts on at most {LIMITS.bulk_rows:,} rows at once; filter first."
        )
    values = tb.target_values(table, index, rows)
    if not values:
        return _refused("None of the rows chosen has a value for this button.")
    runner = _runner(request)
    if runner is None:
        return _refused("Tools are not available right now.", 503)
    who = await _viewer(request, access, table, ())
    try:
        spec = tb.bulk_definition(table, index, values, who)
    except ButtonRefused as refused:
        return JSONResponse(
            {"status": "refused", "message": str(refused)}, status_code=403, headers=dict(_HEADERS)
        )
    db = database(request)
    conversation_id = _conversation_id(access)
    button = StoredButton(
        f"table-{file_id}-{index}", table.buttons_set or "", conversation_id, -1, spec
    )
    reason = clicks.refusal(spec, who.clicker, who.tools, who.policy, who.denied.__contains__)
    if reason is None and spec.needs_confirmation:
        # The confirmation belongs to a saved button, which the person then confirms
        # through the buttons API by its id.
        try:
            made = await store.create_set(
                db, access.user_guid, conversation_id, ButtonSetSpec((spec,))
            )
        except NotOwned:
            reason = "Your role in this conversation does not allow this."
        else:
            button = made.buttons[0]
    if reason is not None:
        outcome = Outcome("refused", reason)
    else:
        outcome = await clicks.click(db, runner, button, who.clicker, policy=who.policy)
    await _audit_click(request, button, outcome, file_id)
    answer = {**outcome.to_json(), "count": len(values)}
    if outcome.status == "confirm":
        answer["button"] = button.id
    return JSONResponse(
        answer, status_code=403 if outcome.status == "refused" else 200, headers=dict(_HEADERS)
    )


# -- Pages and downloads ----------------------------------------------------------------


@router.get("/api/{file_id}/page")
async def table_page(request: Request, file_id: int) -> Response:
    """One page of the table, sorted and filtered over every row."""
    opened = await _open(request, file_id)
    if isinstance(opened, Response):
        return opened
    _, table, access = opened
    try:
        query = parse_query(table, dict(request.query_params))
    except ViewRefused as exc:
        return _refused(str(exc))
    body = await asyncio.to_thread(page_payload, table, query)
    await _draw_buttons(request, table, access, body)
    body["file_id"] = file_id
    return JSONResponse(body, headers=dict(_HEADERS))


async def _state_text(
    request: Request, table: StoredTable, access: ConversationAccess | None, indices: list[int]
) -> dict[int, dict[str, str]]:
    """Each exported row's buttons columns as text: the labels of the toggles that are
    on for the person downloading (only columns whose export is ``state``)."""
    wanted = [c for c in table.button_columns if c.export == "state"]
    if not wanted or access is None or not indices:
        return {}
    by_row, states = await _states(request, table, access, indices, fresh=False)
    out: dict[int, dict[str, str]] = {}
    for index in indices:
        for column in wanted:
            labels = [
                b.label
                for b in by_row[index].get(column.key, [])
                if states.get(b.id, ("", None))[0] == "on"
            ]
            out.setdefault(index, {})[column.key] = "; ".join(labels)
    return out


@router.get("/api/{file_id}/export")
async def table_export(request: Request, file_id: int) -> Response:
    """The current view or all rows, as CSV or Excel."""
    found = await _readable(request, file_id)
    if isinstance(found, Response):
        return found
    access: ConversationAccess | None = None
    if found["conversation_id"] is not None:
        decided = await conversation_access(request, int(found["conversation_id"]), Capability.READ)
        if not isinstance(decided, ConversationAccess):
            return decided
        access = decided
    loaded = await _load(found)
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
    states = await _state_text(request, table, access, indices)
    build = csv_bytes if fmt == "csv" else xlsx_bytes
    data = await asyncio.to_thread(
        build, table, indices, include_hidden=hidden == "1", states=states
    )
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
