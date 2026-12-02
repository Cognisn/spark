"""Helpers for the live tables and buttons checks (wave 42, TB1 to TB15).

The synthetic KVASIR-shaped MCP server (:mod:`tests.live.kvasir_synthetic`) runs in the
stack from ``compose.kvasir.yaml`` beside this file, in web's network namespace, so only
web reaches it (as for the stack's other MCP server). The suite acts on its library
directly, as someone working in KVASIR itself would, through ``docker exec`` in its
own container, and reads which tools were called the same way.

Turns are scripted for the model stub with ``call64`` (:mod:`tests.live.live_helpers`):
one tool call a turn, so a table filled from a search is two turns (the search, then
``create_table`` naming it).
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from tests.live.conftest import Person, Stack, wait_for
from tests.live.live_helpers import PREVIEW_CARD, ok, tool_records, tool_turn

HERE = Path(__file__).resolve().parent
COMPOSE_FILE = HERE / "compose.kvasir.yaml"
SERVER = "kvasir"
SERVICE = "kvasir"
PORT = 8766
MCP_URL = f"http://127.0.0.1:{PORT}/mcp"
BUTTONS_LINE = re.compile(r"\[spark-buttons\] (\{[^\n]*\})")

#: Instance settings the buttons read (spark.buttons.classes).
CLASSES = "buttons.tool_classes"
DISABLED = "buttons.disabled_tools"
#: The tool result limit a table filled from a large result needs.
RESULT_TOKENS = "conversation.max_tool_result_tokens"


# -- the synthetic server in the stack ---------------------------------------------------


def _compose(stack: Stack, *args: str, check: bool = True) -> str:
    env = {**os.environ, "KVASIR_TOOLS": str(HERE)}
    done = subprocess.run(
        [*stack.state["compose"], "-f", str(COMPOSE_FILE), *args],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    if check and done.returncode != 0:
        raise AssertionError(f"docker compose {' '.join(args)}: {done.stderr}")
    return done.stdout


def start_server(stack: Stack) -> None:
    """Start the synthetic server in the stack, or keep the running one, with its library
    as it started. It is not restarted: SPARK keeps its MCP session to it."""
    _compose(stack, "up", "-d", "--no-deps", SERVICE)

    def answering() -> bool:
        try:
            direct(stack, "GET", "/_synthetic/calls")
        except AssertionError:
            return False
        return True

    wait_for(answering, 60, "the synthetic KVASIR server answering", every=2)
    direct(stack, "POST", "/_synthetic/reset")


def stop_server(stack: Stack) -> None:
    _compose(stack, "rm", "-f", "-s", SERVICE, check=False)


_REQUEST = (
    "import json, sys, urllib.request\n"
    "method, path, body = sys.argv[1], sys.argv[2], sys.argv[3]\n"
    "data = body.encode() if body else None\n"
    "req = urllib.request.Request('http://127.0.0.1:{port}' + path, data=data, method=method,"
    " headers={{'Content-Type': 'application/json'}})\n"
    "print(urllib.request.urlopen(req, timeout=10).read().decode())\n"
)


def direct(stack: Stack, method: str, path: str, body: Any = None) -> Any:
    """A request to the synthetic server from inside its own container."""
    container = stack.container(SERVICE)
    payload = json.dumps(body) if body is not None else ""
    done = subprocess.run(
        [
            "docker",
            "exec",
            container,
            "python",
            "-I",
            "-c",
            _REQUEST.format(port=PORT),
            method,
            path,
            payload,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        raise AssertionError(f"{method} {path}: {done.stderr[-500:]}")
    return json.loads(done.stdout)


def set_tags_directly(stack: Stack, document_id: str, tags: list[str]) -> None:
    direct(stack, "POST", f"/_synthetic/tags/{document_id}", {"tags": tags})


def calls(stack: Stack) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = direct(stack, "GET", "/_synthetic/calls")
    return found


# -- SPARK's view of the server ----------------------------------------------------------


def register(admin: Person, url: str = MCP_URL, name: str = SERVER) -> None:
    """Add the synthetic server for administrators and Users, and wait until web has it.

    It is saved switched off and then on, so web opens a new MCP session even when an
    earlier run left one to a server that has since restarted (SPARK keeps a session
    the server no longer knows, and every call is then rejected)."""
    for enabled in (False, True):
        saved = admin.browser.post(
            "/settings/mcp/api/save",
            json={
                "name": name,
                "transport": "http",
                "url": url,
                "enabled": enabled,
                "roles": ["administrator", "user"],
            },
        )
        assert saved.status_code == 200, saved.text

    def connected() -> dict[str, Any] | None:
        listed = admin.browser.get("/settings/mcp/api/list").json()
        entry = next((e for e in listed if e.get("name") == name), None)
        return entry if entry and entry.get("connected") and entry.get("tool_count") else None

    wait_for(connected, 120, f"the {name} MCP server connected", every=2)


def tool_classes(admin: Person) -> dict[str, dict[str, Any]]:
    """The Button tools page's rows, by tool name."""
    found = ok(admin.browser.get("/buttons/api/tools"))
    return {str(t["name"]): t for t in found["tools"]}


def names(admin: Person) -> dict[str, str]:
    """The synthetic server's tools by their own name, as SPARK names them."""
    every = tool_classes(admin)
    found: dict[str, str] = {}
    for short in (
        "search_documents",
        "get_document_tags",
        "get_document_metadata",
        "update_document_tags",
        "tag_documents",
        "delete_document",
        "get_document_binary",
        "render_documents",
        "get_render_job",
    ):
        match = [n for n in every if n == short or n.endswith("_" + short) or n.endswith(short)]
        assert len(match) == 1, (short, sorted(every))
        found[short] = match[0]
    return found


def settings(admin: Person, values: dict[str, Any], base_url: str | None = None) -> None:
    browser = admin.browser.on(base_url) if base_url else admin.browser
    path = "/settings/api/instance"
    ok(browser.post(path, json=values))


# -- turns -------------------------------------------------------------------------------


def search(
    stack: Stack, person: Person, conv: int, tool: str, query: str, limit: int = 50
) -> dict[str, Any]:
    """A turn in which the model searches; the result SPARK passed back, parsed."""
    _e, _first, result = tool_turn(
        stack,
        person,
        conv,
        "Find the documents.",
        tool,
        {"query": query, "limit": limit},
    )
    body = result[result.index("{") :] if "{" in result else result
    found: dict[str, Any] = json.loads(body[: body.rindex("}") + 1])
    return found


def make_table(
    stack: Stack,
    person: Person,
    conv: int,
    title: str,
    definition: dict[str, Any],
    **extra: Any,
) -> tuple[str, dict[str, Any] | None]:
    """A turn in which the model calls create_table: (the result, the card or None)."""
    args = {"title": title, "definition": definition, **extra}
    _e, _first, follow = tool_records(stack, person, conv, "Make the table.", "create_table", args)
    result = str(follow["last"])
    card = PREVIEW_CARD.search(result)
    return result, (json.loads(card.group(1)) if card else None)


def add_buttons(
    stack: Stack, person: Person, conv: int, definition: dict[str, Any]
) -> tuple[str, str | None]:
    """A turn in which the model calls add_buttons: (the result, the set id or None)."""
    _e, _first, follow = tool_records(
        stack, person, conv, "Offer buttons.", "add_buttons", definition
    )
    result = str(follow["last"])
    line = BUTTONS_LINE.search(result)
    return result, (str(json.loads(line.group(1))["set"]) if line else None)


# -- the table and button APIs -----------------------------------------------------------


def page(person: Person, file_id: int, **params: Any) -> Any:
    query = {k: (json.dumps(v) if k == "filters" else v) for k, v in params.items()}
    return person.browser.get(f"/tables/api/{file_id}/page", params=query)


def page_ok(person: Person, file_id: int, **params: Any) -> dict[str, Any]:
    found: dict[str, Any] = ok(page(person, file_id, **params))
    return found


def column_keys(view: dict[str, Any]) -> dict[str, str]:
    return {str(c["name"]): str(c["key"]) for c in view["columns"]}


def cell(view: dict[str, Any], row: dict[str, Any], name: str) -> Any:
    shown = [str(c["name"]) for c in view["columns"]]
    return row["cells"][shown.index(name)]


def buttons_of(view: dict[str, Any], row: dict[str, Any], column: str = "Code") -> dict[str, Any]:
    """A row's buttons cell by label."""
    return {str(b["label"]): b for b in cell(view, row, column)}


def click(person: Person, button_id: str, **body: Any) -> Any:
    return person.browser.post(f"/buttons/api/{button_id}/click", json=body)


def states(person: Person, file_id: int, rows: list[int], fresh: bool = False) -> Any:
    return person.browser.get(
        f"/tables/api/{file_id}/rows",
        params={"rows": ",".join(str(r) for r in rows), "fresh": int(fresh)},
    )


def export(person: Person, file_id: int, fmt: str, view: str, **params: Any) -> Any:
    query: dict[str, Any] = {"format": fmt, "view": view}
    for key, value in params.items():
        query[key] = json.dumps(value) if key == "filters" else value
    return person.browser.get(f"/tables/api/{file_id}/export", params=query)


def csv_rows(body: bytes) -> list[list[str]]:
    text = body.decode("utf-8-sig")
    return list(csv.reader(io.StringIO(text)))


def xlsx_rows(body: bytes) -> list[list[Any]]:
    from openpyxl import load_workbook

    book = load_workbook(io.BytesIO(body))
    sheet = book.active
    assert sheet is not None
    return [list(r) for r in sheet.iter_rows(values_only=True)]


def xlsx_types(body: bytes) -> list[list[str]]:
    """Each cell's stored data type (``s`` string, ``n`` number, ``f`` formula...)."""
    from openpyxl import load_workbook

    book = load_workbook(io.BytesIO(body))
    sheet = book.active
    assert sheet is not None
    return [[c.data_type for c in r] for r in sheet.iter_rows()]


def audited(stack: Stack, action: str, since: float, like: str = "%") -> list[tuple[Any, ...]]:
    return stack.sql(
        "SELECT outcome, resource_type, resource_id, details::text FROM warden.audit_events"
        " WHERE action = %s AND recorded_at >= to_timestamp(%s) AND details::text LIKE %s"
        " ORDER BY id",
        (action, since - 5, like),
    )


def elapsed(start: float) -> float:
    return time.monotonic() - start


def numbered_csv(count: int) -> bytes:
    lines = ["n,label"] + [f"{n},row {n}" for n in range(1, count + 1)]
    return ("\n".join(lines) + "\n").encode("utf-8")


def upload_to(person: Person, conv: int, name: str, body: bytes) -> int:
    resp = person.browser.post(
        "/files/api",
        files={"file": (name, body, "text/csv")},
        data={"conversation_id": str(conv)},
    )
    return int(ok(resp, 201)["file"]["id"])


# -- the coding table ---------------------------------------------------------------------


def read_and_write(n: dict[str, str]) -> dict[str, str]:
    """The classes an administrator gives the synthetic server's tools (TB7)."""
    return {
        n["search_documents"]: "read",
        n["get_document_tags"]: "read",
        n["get_document_metadata"]: "read",
        n["get_document_binary"]: "read",
        n["render_documents"]: "read",
        n["get_render_job"]: "read",
        n["update_document_tags"]: "write",
        n["tag_documents"]: "write",
    }


def _id(column: str) -> dict[str, str]:
    return {"$column": column}


def toggle(n: dict[str, str], label: str, value: str) -> dict[str, Any]:
    return {
        "kind": "toggle",
        "label": label,
        "list": {
            "read": {
                "tool": n["get_document_tags"],
                "arguments": {"document_id": _id("Id")},
            },
            "path": ["tags"],
            "value": value,
            "write": {
                "tool": n["update_document_tags"],
                "arguments": {"document_id": _id("Id")},
                "list_argument": "tags",
            },
        },
    }


def coding_buttons(n: dict[str, str]) -> list[dict[str, Any]]:
    """View native, View PDF (a rendition job) and a toggle per code."""
    return [
        {
            "kind": "open",
            "label": "View native",
            "call": {
                "tool": n["get_document_binary"],
                "arguments": {"document_id": _id("Id")},
            },
            "link_path": ["url"],
        },
        {
            "kind": "open",
            "label": "View PDF",
            "call": {
                "tool": n["render_documents"],
                "arguments": {"document_ids": [_id("Id")]},
            },
            "link_path": ["url"],
            "job": {
                "id_path": ["job_id"],
                "status": {
                    "tool": n["get_render_job"],
                    "arguments": {},
                    "id_argument": "job_id",
                },
                "state_path": ["status"],
                "ready": "ready",
                "failed": "failed",
                "link_path": ["url"],
            },
        },
        toggle(n, "Relevant", "relevant"),
        toggle(n, "Privileged", "privileged"),
    ]


def coding_definition(n: dict[str, str], *, buttons: bool = True) -> dict[str, Any]:
    """Every cell type, filled from the search result, with the coding buttons."""
    columns: list[dict[str, Any]] = [
        {"name": "Title", "type": "text"},
        {"name": "Date", "type": "date"},
        {"name": "Sent", "type": "datetime"},
        {"name": "Score", "type": "number", "format": {"decimals": 1, "unit": "%"}},
        {"name": "Pages", "type": "number"},
        {"name": "Privileged", "type": "boolean"},
        {"name": "Tags", "type": "tags"},
        {"name": "Author", "type": "text"},
        {"name": "Id", "type": "text", "hidden": True},
    ]
    definition: dict[str, Any] = {
        "columns": columns,
        "tool_result": {
            "tool": n["search_documents"],
            "items": "results",
            "fields": {
                "Title": "title",
                "Date": "metadata.date",
                "Sent": "metadata.sent",
                "Score": "score",
                "Pages": "metadata.pages",
                "Privileged": "privileged",
                "Tags": "tags",
                "Author": "metadata.author",
                "Id": "document_id",
            },
        },
    }
    if buttons:
        columns.append(
            {
                "name": "Code",
                "type": "buttons",
                "export": "state",
                "tags_column": "Tags",
                "buttons": coding_buttons(n),
            }
        )
        definition["table_buttons"] = [
            {
                "kind": "action",
                "label": "Tag as reviewed",
                "call": {
                    "tool": n["tag_documents"],
                    "arguments": {"document_ids": _id("Id"), "tags": ["reviewed"]},
                },
                "targets": "document_ids",
                "scopes": ["selected", "view", "all"],
            }
        ]
    return definition
