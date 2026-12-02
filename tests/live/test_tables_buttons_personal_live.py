"""Tables, buttons and the tables-and-buttons skill in personal mode (wave 42, kick-off scope
4; TB2 to TB14).

A personal-mode SPARK runs from this repository on the host (``personal_app``), with an
Ollama connection to the stack's model stub, and the synthetic KVASIR-shaped MCP server
(:mod:`tests.live.kvasir_synthetic`) runs beside it on the host, on a loopback port of
the slot's block. The one local user classes the server's tools on the Button tools
list (saved in ``config.yaml``), makes the coding table from a search, opens, codes and
bulk-tags documents by clicking, chooses a reply, is told of the clicks on the next
turn, and is offered the skill. Data are synthetic.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import httpx
import pytest

from tests.live import tables_buttons as tb
from tests.live.client import Browser, named
from tests.live.conftest import Person, Stack, wait_for
from tests.live.live_helpers import PREVIEW_CARD, call64, chats_since, offers_skill, ok
from tests.live.personal_app import PersonalApp

pytestmark = [pytest.mark.integration, pytest.mark.timeout(1800)]

MODEL = "ollama/llama3-stub"
#: The synthetic server's port: the slot's block, offset 70.
SERVER_OFFSET = 70


@dataclass
class Personal:
    app: PersonalApp
    browser: Browser
    person: Person
    server: str
    names: dict[str, str]


def _server(port: int) -> Iterator[str]:
    env = {**os.environ, "KVASIR_SYNTHETIC_PORT": str(port)}
    process = subprocess.Popen(
        [sys.executable, "-I", str(tb.HERE / "kvasir_synthetic.py")],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}"
    try:

        def answering() -> bool:
            try:
                return httpx.get(f"{url}/_synthetic/calls", timeout=5).status_code == 200
            except httpx.HTTPError:
                return False

        wait_for(answering, 60, "the synthetic KVASIR server on the host")
        yield url
    finally:
        process.terminate()
        process.wait(timeout=30)


@pytest.fixture(scope="module")
def personal(stack: Stack) -> Iterator[Personal]:
    port = int(stack.state["ports"]["web"])
    server_gen = _server(port + SERVER_OFFSET)
    server = next(server_gen)
    home = stack.sandbox / "personal" / f"tables-{stack.run}"
    app = PersonalApp(home, port + 50, int(stack.state["ports"]["stub"]))
    browser = app.start()
    try:
        ok(
            browser.post(
                "/api/connections/ollama/overlays",
                json={
                    "model_id": "llama3-stub",
                    "kind": "chat",
                    "context_window": 131072,
                    "output_limit": 8192,
                    "tools": True,
                    "residency_scope": "local",
                },
            )
        )

        def offered() -> bool:
            models = browser.get("/conversations/api/models").json()["models"]
            return any(m["id"] == MODEL for m in models)

        wait_for(offered, 60, f"{MODEL} offered in personal mode")
        person = Person("local", "", browser, None, {})
        tb.register(person, f"{server}/mcp")
        names = tb.names(person)
        yield Personal(app, browser, person, server, names)
    finally:
        app.stop()
        try:
            next(server_gen)
        except StopIteration:
            pass


def _turn(stack: Stack, browser: Browser, conv: int, text: str) -> dict[str, Any]:
    """A turn on the personal app: the request carrying the tool result (or the first)."""
    marker = f"personal-{time.time_ns()}"
    since = time.time()
    events = browser.chat(conv, f"{text} {marker}")
    assert named(events, "complete"), [(e.name, e.data) for e in events][-5:]
    sent = [r for r in chats_since(stack, since) if marker in r["user"]]
    assert sent, "the personal turn never reached the stub"
    follow = [r for r in sent if r["last_role"] == "tool"]
    return follow[0] if follow else sent[0]


def _calls(server: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = httpx.get(f"{server}/_synthetic/calls", timeout=10).json()
    return found


def test_personal_mode_codes_documents_from_a_table_and_offers_the_skill(
    stack: Stack, personal: Personal
) -> None:
    """Scope 4: in personal mode the local user is offered the tables-and-buttons skill;
    the synthetic server's tools arrive destructive until classed on the Button tools
    list (config.yaml); the coding table is made from a search; a toggle codes a
    document keeping its other tags, an open button shows the native file, a bulk tag
    confirms its count, a reply set locks after its choice; the next turn is told of the
    clicks."""
    browser, n = personal.browser, personal.names
    found = ok(
        browser.post("/conversations/api/create", json={"name": "Review", "model_id": MODEL}),
        200,
        201,
    )
    conv = int(found.get("conversation_id") or found.get("id") or found["conversation"]["id"])

    first = _turn(stack, browser, conv, "[[tokens 2]]")
    assert offers_skill(first["system"], "tables-and-buttons"), first["system"][-3000:]
    loaded = _turn(stack, browser, conv, call64("use_skill", {"skill_name": "tables-and-buttons"}))
    assert "is loaded" in loaded["last"], loaded["last"]

    assert tb.tool_classes(personal.person)[n["update_document_tags"]]["class"] == "destructive"
    search = _turn(stack, browser, conv, call64(n["search_documents"], {"query": "*", "limit": 50}))
    assert '"total": 12' in search["last"], search["last"][:500]
    refused = _turn(
        stack,
        browser,
        conv,
        call64("create_table", {"title": "Unclassed", "definition": tb.coding_definition(n)}),
    )
    assert "The table was not made" in refused["last"], refused["last"]

    ok(browser.post("/settings/api/save", json={tb.CLASSES: tb.read_and_write(n)}))
    assert tb.tool_classes(personal.person)[n["update_document_tags"]]["class"] == "write"
    made = _turn(
        stack,
        browser,
        conv,
        call64("create_table", {"title": "Documents", "definition": tb.coding_definition(n)}),
    )
    card = PREVIEW_CARD.search(made["last"])
    assert card, made["last"]
    file_id = int(json.loads(card.group(1))["file_id"])
    view = tb.page_ok(personal.person, file_id)
    assert view["total"] == 12 and "Id" not in [c["name"] for c in view["columns"]]
    row = view["rows"][0]
    buttons = tb.buttons_of(view, row)

    before = len(_calls(personal.server))
    toggled = ok(tb.click(personal.person, buttons["Relevant"]["id"]))
    assert toggled["state"] == "on", toggled
    writes = [c for c in _calls(personal.server)[before:] if c["tool"] == "update_document_tags"]
    assert writes == [
        {
            "tool": "update_document_tags",
            "arguments": {"document_id": "DOC-001", "tags": ["contract", "relevant"]},
        }
    ], writes
    opened = ok(tb.click(personal.person, buttons["View native"]["id"]))
    assert opened["status"] == "done" and opened["card"]["type"].startswith("text/plain")
    url = f"/tables/api/{file_id}/bulk"
    asked = ok(browser.post(url, json={"button": 0, "scope": "selected", "rows": [1, 2]}))
    assert asked["status"] == "confirm" and asked["count"] == 2, asked
    done = ok(
        tb.click(
            personal.person,
            asked["button"],
            confirmation=asked["confirmation"]["token"],
        )
    )
    assert done["status"] == "done", done
    assert _calls(personal.server)[-1]["arguments"]["document_ids"] == [
        "DOC-002",
        "DOC-003",
    ]

    reply = {"reply": {"options": [{"id": "yes", "label": "Yes"}, {"id": "no", "label": "No"}]}}
    offered = _turn(stack, browser, conv, call64("add_buttons", reply))
    line = tb.BUTTONS_LINE.search(offered["last"])
    assert line, offered["last"]
    set_id = json.loads(line.group(1))["set"]
    chosen = ok(browser.post(f"/buttons/api/{set_id}/choose", json={"options": ["yes"]}))
    assert chosen["set"]["reply"]["locked"] is True and chosen["message"] == "Yes"
    assert (
        browser.post(f"/buttons/api/{set_id}/choose", json={"options": ["no"]}).status_code == 409
    )

    # The clicks before that turn were its note; the reply choice is the next one's.
    note = offered["context"]
    assert 'The user turned "Relevant" on' in note and "DOC-001" in note, note
    assert 'clicked "View native"' in note and 'clicked "Tag as reviewed"' in note, note
    assert "DOC-002" in note and "DOC-003" in note, note
    told = _turn(stack, browser, conv, f"{chosen['message']} [[tokens 2]]")
    context = told["context"]
    assert 'The user chose the reply option "Yes" (id yes).' in context, context
    assert "Relevant" not in context, "the same clicks were told twice"
