"""Tables and buttons on the live stack, end to end (wave 42, rulings TB1 to TB15).

The flow they were built for: ask for documents about a subject, get a table with View
PDF, View native and tag toggles per row, review and code the documents by clicking,
then ask the model about what was coded. The documents come from a synthetic
KVASIR-shaped MCP server (:mod:`tests.live.kvasir_synthetic`) run in the stack; turns
are scripted for the model stub, so no live model is called.

People: an owner, a Contributor and a Read-only member of the owner's conversation,
and a non-member, all invited Users; the first administrator classes and switches the
tools. Users, documents and data are synthetic.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest

from tests.live import tables_buttons as tb
from tests.live.conftest import Person, Stack, invite_and_accept, wait_for
from tests.live.live_helpers import chats_since, new_conversation, ok, turn

pytestmark = [pytest.mark.integration, pytest.mark.timeout(1800)]


@dataclass
class Team:
    owner: Person
    contributor: Person
    viewer: Person
    outsider: Person


@pytest.fixture(scope="module")
def team(stack: Stack, admin: Person, configured: None) -> Iterator[Team]:
    people = [
        invite_and_accept(stack, admin, f"{who}-{stack.run}@example.com", "user")
        for who in ("tess", "carl", "rita", "nell")
    ]
    yield Team(*people)
    for person in people:
        person.browser.close()


@pytest.fixture(scope="module")
def kv(stack: Stack, admin: Person, configured: None) -> Iterator[dict[str, str]]:
    """The synthetic server, started fresh and added for Users; its tools' names as SPARK
    gives them. The administrator's classes and switches start empty."""
    tb.start_server(stack)
    tb.settings(admin, {tb.CLASSES: {}, tb.DISABLED: []})
    tb.register(admin)
    yield tb.names(admin)
    tb.settings(admin, {tb.CLASSES: {}, tb.DISABLED: []})


@pytest.fixture(scope="module")
def classed(admin: Person, kv: dict[str, str]) -> dict[str, str]:
    tb.settings(admin, {tb.CLASSES: tb.read_and_write(kv)})
    return kv


@dataclass
class Coding:
    conv: int
    file_id: int
    result: str


@pytest.fixture(scope="module")
def coding(stack: Stack, team: Team, classed: dict[str, str], model_id: str) -> Coding:
    """The owner's conversation, shared with a Contributor and a Read-only member, with
    the coding table made from a search of the synthetic library."""
    conv = new_conversation(team.owner, model_id, f"Supplier review {stack.run}")
    for person, role in ((team.contributor, "contributor"), (team.viewer, "viewer")):
        body = {"user_id": person.warden_id, "role": role}
        ok(team.owner.browser.post(f"/conversations/api/{conv}/members", json=body))
    found = tb.search(stack, team.owner, conv, classed["search_documents"], "*")
    assert found["total"] == 12, found
    result, card = tb.make_table(
        stack,
        team.owner,
        conv,
        "Supplier documents for review",
        tb.coding_definition(classed),
        caption="Open each document, then code it.",
    )
    assert card is not None, result
    return Coding(conv, int(card["file_id"]), result)


# -- scope 1: the table -------------------------------------------------------------------


def test_a_table_is_filled_from_a_search_and_read_by_role(
    stack: Stack, team: Team, coding: Coding
) -> None:
    """TB2, TB3, TB4, TB11: the table is filled from the synthetic server's result, with
    every value as the tool returned it; the hidden id never reaches the page; the owner,
    the Contributor and the Read-only member read it, a non-member gets 404."""
    assert "12 rows and 10 columns" in coding.result, coding.result
    assert "Each row has its own buttons (48 in all)" in coding.result, coding.result
    view = tb.page_ok(team.owner, coding.file_id)
    assert (view["total"], view["matched"], view["pages"]) == (12, 12, 1), view
    shown = [c["name"] for c in view["columns"]]
    assert "Id" not in shown and shown[-1] == "Code", shown
    assert view["hidden_columns"] == 1 or view["hidden_columns"] == ["Id"], view
    assert "DOC-0" not in str([r["cells"][:-1] for r in view["rows"]])
    first = view["rows"][0]
    assert tb.cell(view, first, "Title") == "Supplier agreement with Example Pty Ltd"
    assert tb.cell(view, first, "Tags") == ["contract"]
    assert set(tb.buttons_of(view, first)) == {
        "View native",
        "View PDF",
        "Relevant",
        "Privileged",
    }
    for person in (team.contributor, team.viewer):
        theirs = tb.page_ok(person, coding.file_id)
        assert theirs["total"] == 12 and [r["row"] for r in theirs["rows"]] == list(range(12))
    assert tb.page(team.outsider, coding.file_id).status_code == 404
    panel = ok(team.owner.browser.get(f"/artefacts/api/{coding.conv}"))
    assert coding.file_id in [a["file_id"] for a in panel["generated"]], panel["generated"]


def _titles(view: dict[str, Any]) -> list[str]:
    return [str(tb.cell(view, r, "Title")) for r in view["rows"]]


def test_every_column_type_sorts_and_filters_on_the_server(team: Team, coding: Coding) -> None:
    """TB2, TB4, TB5: sort by number, date and text both ways over every row; a filter per
    cell type (text, number, date, date and time, yes or no, tags); several at once; a
    buttons column cannot be sorted or filtered."""
    view = tb.page_ok(team.viewer, coding.file_id)
    key = tb.column_keys(view)
    by_score = tb.page_ok(team.viewer, coding.file_id, sort=key["Score"], dir="desc")
    scores = [tb.cell(by_score, r, "Score") for r in by_score["rows"]]
    assert scores == sorted(scores, reverse=True) and scores[0] == 92.5, scores
    by_date = tb.page_ok(team.viewer, coding.file_id, sort=key["Date"], dir="asc")
    dates = [tb.cell(by_date, r, "Date") for r in by_date["rows"]]
    assert dates == sorted(dates) and dates[0] == "2025-08-01", dates
    by_title = tb.page_ok(team.viewer, coding.file_id, sort=key["Title"], dir="asc")
    titles = _titles(by_title)
    assert titles == sorted(titles, key=str.lower) or titles == sorted(titles), titles

    def matched(filters: dict[str, Any]) -> list[str]:
        found = tb.page_ok(team.viewer, coding.file_id, filters=filters)
        assert found["total"] == 12 and found["matched"] == len(found["rows"]), found
        return sorted(_titles(found))

    assert matched({key["Title"]: {"contains": "SUPPLIER"}}) == [
        "Board minutes on the supplier dispute",
        "Supplier agreement with Example Pty Ltd",
        "Supplier invoice 1042",
        "Supplier pricing schedule",
    ]
    assert matched({key["Score"]: {"min": 80, "max": 90}}) == [
        "Legal advice on termination",
        "Supplier pricing schedule",
    ]
    assert matched({key["Date"]: {"from": "2026-04-01", "to": "2026-06-30"}}) == [
        "Board minutes on the supplier dispute",
        "Email thread about delivery delays",
        "Legal advice on termination",
    ]
    assert matched(
        {key["Sent"]: {"from": "2026-03-09T23:00:00Z", "to": "2026-03-10T00:00:00Z"}}
    ) == ["Supplier pricing schedule"]
    assert matched({key["Privileged"]: {"is": True}}) == [
        "Board minutes on the supplier dispute",
        "Legal advice on termination",
    ]
    assert matched({key["Tags"]: {"includes": "INVOICE"}}) == ["Supplier invoice 1042"]
    assert matched({key["Title"]: {"contains": "supplier"}, key["Privileged"]: {"is": False}}) == [
        "Supplier agreement with Example Pty Ltd",
        "Supplier invoice 1042",
        "Supplier pricing schedule",
    ]
    assert tb.page(team.viewer, coding.file_id, sort=key["Code"]).status_code == 400
    refused = tb.page(team.viewer, coding.file_id, filters={key["Code"]: {"contains": "x"}})
    assert refused.status_code == 400, refused.text
    assert (
        tb.page(team.viewer, coding.file_id, filters={key["Score"]: {"contains": "x"}}).status_code
        == 400
    )


FORMULAS = (
    '=HYPERLINK("http://example.com","open me")',
    "+61 2 5550 0100 call notes",
    "-2+3 budget variance",
    "@SUM(1,2) spreadsheet export",
)


def test_csv_and_excel_downloads_of_the_view_and_of_all_rows(
    stack: Stack, team: Team, coding: Coding
) -> None:
    """TB2, TB4, TB5: CSV and Excel of the current view (filtered and sorted) and of all
    rows, opened as files: the hidden id only when chosen, the buttons column as the
    toggles that are on, no cell a formula; a Read-only member may download, a
    non-member gets 404; each download is audited."""
    since = time.time()
    view = tb.page_ok(team.owner, coding.file_id)
    key = tb.column_keys(view)
    query = {"sort": key["Score"], "dir": "desc", "filters": {key["Score"]: {"min": 60}}}

    raw = tb.export(team.viewer, coding.file_id, "csv", "current", **query)
    assert raw.status_code == 200, raw.text[:500]
    assert raw.headers["content-type"].startswith("text/csv")
    assert "Supplier documents for review.csv" in raw.headers.get("content-disposition", "")
    rows = tb.csv_rows(raw.content)
    heading = rows[0]
    assert heading[:5] == ["Title", "Date", "Sent (UTC)", "Score (%)", "Pages"], heading
    assert "Id" not in heading and heading[-1] == "Code", heading
    body = rows[1:]
    assert [r[0] for r in body] == [
        "Supplier agreement with Example Pty Ltd",
        "Legal advice on termination",
        "Supplier pricing schedule",
        "Board minutes on the supplier dispute",
        "Supplier invoice 1042",
    ], body

    every = tb.csv_rows(tb.export(team.owner, coding.file_id, "csv", "all", hidden=1).content)
    assert len(every) == 13 and "Id" in every[0], every[0]
    ids = [r[every[0].index("Id")] for r in every[1:]]
    assert ids == [f"DOC-{n:03d}" for n in range(1, 13)], ids
    titles = [r[0] for r in every[1:]]
    for formula in FORMULAS:
        assert "'" + formula in titles, (formula, titles)

    excel = tb.export(team.viewer, coding.file_id, "xlsx", "all")
    assert excel.status_code == 200 and excel.content[:2] == b"PK"
    sheet = tb.xlsx_rows(excel.content)
    assert len(sheet) == 13 and "Id" not in sheet[0], sheet[0]
    for formula in FORMULAS:
        assert formula in [r[0] for r in sheet[1:]], formula
    kinds = tb.xlsx_types(excel.content)
    assert all(row[0] == "s" for row in kinds[1:]), kinds
    assert not any("f" in row for row in kinds), "a cell was written as a formula"
    filtered = tb.xlsx_rows(
        tb.export(team.owner, coding.file_id, "xlsx", "current", **query).content
    )
    assert [r[0] for r in filtered[1:]] == [r[0] for r in body]

    assert tb.export(team.outsider, coding.file_id, "csv", "all").status_code == 404
    rows_audited = wait_for(
        lambda: tb.audited(stack, "spark.file.downloaded", since, "%table_%"),
        30,
        "the downloads audited",
    )
    assert len(rows_audited) >= 4, rows_audited


def test_paging_and_the_row_limits_at_their_edge(
    stack: Stack, admin: Person, team: Team, classed: dict[str, str], model_id: str
) -> None:
    """TB5: a table of exactly 5,000 rows (a CSV file) is made and paged on the server to
    its last row, at 50 a page and at the largest page of 200; 5,001 rows are refused
    whole. A table with buttons holds 500 rows from a search; 501 are refused."""
    conv = new_conversation(team.owner, model_id, f"Limits {stack.run}")
    for count, made in ((5000, True), (5001, False)):
        body = tb.numbered_csv(count)
        file_id = tb.upload_to(team.owner, conv, f"rows-{count}.csv", body)
        definition: dict[str, Any] = {
            "columns": [{"name": "N", "type": "number"}, {"name": "Label", "type": "text"}],
            "file": {"file_id": file_id, "fields": {"N": "n", "Label": "label"}},
        }
        result, card = tb.make_table(stack, team.owner, conv, f"Rows {count}", definition)
        if not made:
            assert card is None and "The table was not made" in result, result
            assert "5,000" in result, result
            continue
        assert card is not None, result
        first = tb.page_ok(team.owner, int(card["file_id"]))
        assert (first["total"], first["pages"], len(first["rows"])) == (5000, 100, 50), first
        last = tb.page_ok(team.owner, int(card["file_id"]), page=100)
        assert [r["row"] for r in last["rows"]] == list(range(4950, 5000))
        assert tb.cell(last, last["rows"][-1], "N") == 5000
        widest = tb.page_ok(team.owner, int(card["file_id"]), size=200, page=25)
        assert len(widest["rows"]) == 200 and widest["pages"] == 25, widest["pages"]
        assert tb.page(team.owner, int(card["file_id"]), size=201).status_code == 400
        assert tb.page(team.owner, int(card["file_id"]), page=101).status_code in (200, 400)

    tb.settings(admin, {tb.RESULT_TOKENS: 200000})
    try:
        for count, made in ((500, True), (501, False)):
            found = tb.search(
                stack, team.owner, conv, classed["search_documents"], f"bulk:{count}", 1000
            )
            assert found["total"] == count
            definition = tb.coding_definition(classed, buttons=False)
            definition["columns"].append(
                {"name": "Open", "type": "buttons", "buttons": tb.coding_buttons(classed)[:1]}
            )
            result, card = tb.make_table(stack, team.owner, conv, f"Bulk {count}", definition)
            if made:
                assert card is not None, result
                assert "500 rows" in result and "(500 in all)" in result, result
                last = tb.page_ok(team.owner, int(card["file_id"]), page=10)
                assert tb.buttons_of(last, last["rows"][-1], "Open")["View native"]["enabled"]
            else:
                assert card is None and "500" in result, result
    finally:
        tb.settings(admin, {tb.RESULT_TOKENS: 4000})


# -- scope 2: buttons ---------------------------------------------------------------------


@pytest.mark.xfail(
    strict=True,
    reason="Q115: conduit 0.1.0 drops MCP Tool.annotations (D310), so every MCP tool arrives "
    "without hints and is classed destructive",
)
def test_the_mcp_hints_class_the_synthetic_tools(admin: Person, kv: dict[str, str]) -> None:
    """TB7: an MCP tool takes its default class from its server's hints: read-only for
    readOnlyHint, write when destructiveHint is false, destructive otherwise; a tool with
    no hints is destructive."""
    rows = tb.tool_classes(admin)
    defaults = {short: rows[kv[short]]["default"] for short in kv}
    assert {s: rows[kv[s]]["source"] for s in kv} == {s: "mcp" for s in kv}
    for short in ("get_document_binary", "render_documents", "get_render_job"):
        assert defaults[short] == "destructive", defaults
    assert defaults["delete_document"] == "destructive", defaults
    assert defaults["search_documents"] == "read", defaults
    assert defaults["get_document_tags"] == "read", defaults
    assert defaults["update_document_tags"] == "write", defaults


def test_a_tool_without_hints_is_refused_until_an_administrator_classes_it(
    stack: Stack, admin: Person, team: Team, kv: dict[str, str], model_id: str
) -> None:
    """TB7: with no classes set, a table whose buttons use the synthetic server's tools
    is refused (they arrive as destructive) and so is add_buttons; a User can neither see
    the Button tools list nor class a tool; once the administrator classes them read and
    write, the same table is made."""
    tb.settings(admin, {tb.CLASSES: {}})
    try:
        conv = new_conversation(team.owner, model_id, f"Unclassed {stack.run}")
        tb.search(stack, team.owner, conv, kv["search_documents"], "supplier")
        result, card = tb.make_table(stack, team.owner, conv, "Unclassed", tb.coding_definition(kv))
        assert card is None and "The table was not made" in result, result
        assert "destructive" in result, result
        button = {
            "buttons": [
                tb.coding_buttons(kv)[0]
                | {
                    "call": {
                        "tool": kv["get_document_binary"],
                        "arguments": {"document_id": "DOC-001"},
                    }
                }
            ]
        }
        answer, set_id = tb.add_buttons(stack, team.owner, conv, button)
        assert set_id is None and "destructive" in answer, answer
        assert team.owner.browser.get("/buttons/api/tools").status_code == 403
        refused = team.owner.browser.post(
            "/settings/api/instance", json={tb.CLASSES: tb.read_and_write(kv)}
        )
        assert refused.status_code in (401, 403), refused.text
        assert team.owner.browser.get("/admin/button-tools").status_code in (403, 404)
        tb.settings(admin, {tb.CLASSES: tb.read_and_write(kv)})
        rows = tb.tool_classes(admin)
        assert rows[kv["get_document_binary"]]["class"] == "read"
        assert rows[kv["get_document_binary"]]["overridden"] is True
        result, card = tb.make_table(stack, team.owner, conv, "Classed", tb.coding_definition(kv))
        assert card is not None, result
        answer, set_id = tb.add_buttons(stack, team.owner, conv, button)
        assert set_id is not None, answer
    finally:
        tb.settings(admin, {tb.CLASSES: tb.read_and_write(kv)})


def _row(view: dict[str, Any], title: str) -> dict[str, Any]:
    return next(r for r in view["rows"] if tb.cell(view, r, "Title") == title)


AGREEMENT = "Supplier agreement with Example Pty Ltd"  # DOC-001, row 0
PRICING = "Supplier pricing schedule"  # DOC-002, row 1
MINUTES = "Board minutes on the supplier dispute"  # DOC-003, row 2


def test_open_buttons_show_the_native_file_and_the_pdf_rendition_and_keep_them(
    stack: Stack, team: Team, coding: Coding
) -> None:
    """TB12: View native opens the document's own file in the preview pane; View PDF asks
    for a rendition, waits on its job (reading its progress) and opens the PDF. Each is
    kept in the clicker's artefacts and reused on the next click while the link is the
    same. A Read-only member may open documents too, as themselves."""
    view = tb.page_ok(team.owner, coding.file_id)
    buttons = tb.buttons_of(view, _row(view, AGREEMENT))
    native = buttons["View native"]
    assert native["kind"] == "open" and native["class"] == "read" and native["enabled"], native
    assert native["detail"]["tool"].endswith("get_document_binary"), native["detail"]
    assert "DOC-001" in native["detail"]["target"], native["detail"]
    opened = ok(tb.click(team.owner, native["id"]))
    assert opened["status"] == "done" and opened["reused"] is False, opened
    card = opened["card"]
    assert card["conversation_id"] == coding.conv and card["type"].startswith("text/plain"), card
    again = ok(tb.click(team.owner, native["id"]))
    assert again["reused"] is True and again["card"]["file_id"] == card["file_id"], again
    panel = ok(team.owner.browser.get(f"/artefacts/api/{coding.conv}"))
    assert card["file_id"] in [a["file_id"] for a in panel["generated"]], panel["generated"]

    before = len(tb.calls(stack))
    pdf = tb.buttons_of(view, _row(view, PRICING))["View PDF"]
    started = time.monotonic()
    rendered = ok(tb.click(team.owner, pdf["id"]))
    waited = tb.elapsed(started)
    assert rendered["status"] == "done", rendered
    assert rendered["card"]["type"] == "application/pdf", rendered["card"]
    made = [c for c in tb.calls(stack)[before:]]
    assert [c["tool"] for c in made] == [
        "render_documents",
        "get_render_job",
        "get_render_job",
    ], made
    assert made[0]["arguments"] == {"document_ids": ["DOC-002"]}, made[0]
    assert waited >= 1.5, f"the job was not waited on ({waited:.1f}s)"

    mine = ok(tb.click(team.viewer, native["id"]))
    assert mine["status"] == "done" and mine["reused"] is False, mine
    assert mine["card"]["file_id"] != card["file_id"], "the viewer was given the owner's copy"


def test_tag_toggles_show_live_state_and_keep_the_other_tags(
    stack: Stack, team: Team, coding: Coding
) -> None:
    """TB9: the toggles' states are read for the rows asked for, as the viewer; a click
    reads the tags immediately before writing and keeps the other tags; a change made
    directly in the library shows at the next fresh read, and at once after the brief
    cache; the tags column shows the tags as they are now."""
    view = tb.page_ok(team.owner, coding.file_id)
    row = _row(view, AGREEMENT)
    toggles = tb.buttons_of(view, row)
    relevant, privileged = toggles["Relevant"], toggles["Privileged"]
    assert relevant["class"] == "write" and relevant["enabled"], relevant
    key = tb.column_keys(view)["Tags"]

    def read(person: Person, fresh: bool = False) -> dict[str, Any]:
        found = ok(tb.states(person, coding.file_id, [row["row"]], fresh))
        entry: dict[str, Any] = found["rows"][0]
        return entry

    first = read(team.owner)
    assert first["states"][relevant["id"]] == "off" and first["states"][privileged["id"]] == "off"
    assert first["tags"][key] == ["contract"], first

    before = len(tb.calls(stack))
    clicked = ok(tb.click(team.owner, relevant["id"]))
    assert clicked == {"status": "done", "message": "", "state": "on"}, clicked
    made = tb.calls(stack)[before:]
    assert [c["tool"] for c in made][:2] == ["get_document_tags", "update_document_tags"], made
    assert made[1]["arguments"] == {"document_id": "DOC-001", "tags": ["contract", "relevant"]}
    after = read(team.owner, fresh=True)
    assert after["states"][relevant["id"]] == "on" and after["tags"][key] == [
        "contract",
        "relevant",
    ], after

    tb.set_tags_directly(stack, "DOC-001", ["privileged"])
    cached = read(team.owner)
    assert cached["states"][relevant["id"]] == "on", "the reading was not kept briefly"
    fresh = read(team.owner, fresh=True)
    assert fresh["states"] == {relevant["id"]: "off", privileged["id"]: "on"}, fresh
    assert fresh["tags"][key] == ["privileged"], fresh
    time.sleep(16)
    assert read(team.contributor)["states"][privileged["id"]] == "on"
    state = ok(team.owner.browser.get("/buttons/api/state", params={"ids": privileged["id"]}))
    assert state["states"] == {privileged["id"]: "on"}, state

    off = ok(tb.click(team.owner, privileged["id"]))
    assert off["state"] == "off", off
    assert tb.direct(stack, "GET", "/_synthetic/calls")[-1] == {
        "tool": "get_document_tags",
        "arguments": {"document_id": "DOC-001"},
    }
    ok(tb.click(team.owner, relevant["id"]))
    assert read(team.owner, fresh=True)["tags"][key] == ["relevant"]


def test_a_bulk_tag_confirms_its_count_once(stack: Stack, team: Team, coding: Coding) -> None:
    """TB8: a table button over the rows ticked, the current view or every row asks once
    with the count before a write over several items; the confirmed click runs one call
    with every id; the token works once; one row runs at once."""
    view = tb.page_ok(team.owner, coding.file_id)
    table_button = view["table_buttons"][0]
    assert table_button["label"] == "Tag as reviewed" and table_button["class"] == "write"
    assert table_button["enabled"] and table_button["scopes"] == ["selected", "view", "all"]
    url = f"/tables/api/{coding.file_id}/bulk"
    asked = ok(
        team.owner.browser.post(url, json={"button": 0, "scope": "selected", "rows": [2, 3, 4]})
    )
    assert asked["status"] == "confirm" and asked["count"] == 3, asked
    assert asked["confirmation"]["count"] == 3 and "3 items" in asked["message"], asked
    before = len(tb.calls(stack))
    assert not [c for c in tb.calls(stack)[before:] if c["tool"] == "tag_documents"]
    token = asked["confirmation"]["token"]
    done = ok(tb.click(team.owner, asked["button"], confirmation=token))
    assert done["status"] == "done", done
    made = [c for c in tb.calls(stack)[before:] if c["tool"] == "tag_documents"]
    assert made == [
        {
            "tool": "tag_documents",
            "arguments": {"document_ids": ["DOC-003", "DOC-004", "DOC-005"], "tags": ["reviewed"]},
        }
    ], made
    reused = tb.click(team.owner, asked["button"], confirmation=token)
    assert reused.status_code == 403 and "used or has expired" in reused.text, reused.text

    key = tb.column_keys(view)
    filters = {key["Privileged"]: {"is": True}}
    in_view = ok(
        team.owner.browser.post(
            url, json={"button": 0, "scope": "view", "query": {"filters": filters}}
        )
    )
    assert in_view["status"] == "confirm" and in_view["count"] == 2, in_view
    every = ok(team.owner.browser.post(url, json={"button": 0, "scope": "all"}))
    assert every["status"] == "confirm" and every["count"] == 12, every
    one = ok(team.owner.browser.post(url, json={"button": 0, "scope": "selected", "rows": [7]}))
    assert one["status"] == "done" and one["count"] == 1, one
    assert tb.calls(stack)[-1]["arguments"]["document_ids"] == ["DOC-008"]
    tags = ok(tb.states(team.owner, coding.file_id, [2, 7], fresh=True))
    assert all("reviewed" in r["tags"][key["Tags"]] for r in tags["rows"]), tags


def test_each_role_clicks_as_itself_and_a_non_member_is_refused(
    stack: Stack, team: Team, coding: Coding
) -> None:
    """TB11: the Read-only member sees the toggles disabled with the reason but still sees
    their state, may open documents, and is refused a toggle or a bulk write; the
    Contributor may toggle; a non-member gets 404 from every route."""
    view = tb.page_ok(team.viewer, coding.file_id)
    row = _row(view, MINUTES)
    buttons = tb.buttons_of(view, row)
    toggle_view = buttons["Privileged"]
    assert toggle_view["enabled"] is False, toggle_view
    assert toggle_view["reason"] == "Read-only members can use read buttons only.", toggle_view
    assert buttons["View native"]["enabled"] is True
    assert view["table_buttons"][0]["enabled"] is False, view["table_buttons"]
    seen = ok(tb.states(team.viewer, coding.file_id, [row["row"]], fresh=True))["rows"][0]
    assert seen["states"].get(toggle_view["id"]) in ("on", "off"), seen
    refused = tb.click(team.viewer, toggle_view["id"])
    assert refused.status_code == 403 and "Read-only" in refused.json()["message"], refused.text
    bulk = team.viewer.browser.post(
        f"/tables/api/{coding.file_id}/bulk", json={"button": 0, "scope": "all"}
    )
    assert bulk.status_code == 403, bulk.text

    by_contributor = ok(tb.click(team.contributor, toggle_view["id"]))
    assert by_contributor["status"] == "done", by_contributor
    assert tb.calls(stack)[-2]["tool"] == "update_document_tags"

    outsider = team.outsider
    assert tb.click(outsider, toggle_view["id"]).status_code == 404
    assert tb.states(outsider, coding.file_id, [row["row"]]).status_code == 404
    assert tb.export(outsider, coding.file_id, "csv", "all").status_code == 404
    assert (
        outsider.browser.post(
            f"/tables/api/{coding.file_id}/bulk", json={"button": 0, "scope": "all"}
        ).status_code
        == 404
    )
    state = ok(outsider.browser.get("/buttons/api/state", params={"ids": toggle_view["id"]}))
    assert state["states"] == {}, state
    since = time.time() - 600
    refusals = tb.audited(stack, "spark.buttons.refused", since, f"%{coding.conv}%")
    assert refusals, "the Read-only refusal was not audited"


def test_a_destructive_tool_never_runs_from_a_button(
    stack: Stack, admin: Person, team: Team, coding: Coding, classed: dict[str, str]
) -> None:
    """TB7: a button bound to the destructive delete tool is refused when it is made, even
    as an administrator's class allows its siblings; a tool an administrator reclasses
    as destructive is refused at the next click of a button already made."""
    delete = {
        "buttons": [
            {
                "kind": "action",
                "label": "Delete",
                "call": {
                    "tool": classed["delete_document"],
                    "arguments": {"document_id": "DOC-008"},
                },
            }
        ]
    }
    answer, set_id = tb.add_buttons(stack, team.owner, coding.conv, delete)
    assert set_id is None and "destructive" in answer, answer
    assert "delete_document" not in [c["tool"] for c in tb.calls(stack)]

    view = tb.page_ok(team.owner, coding.file_id)
    relevant = tb.buttons_of(view, _row(view, PRICING))["Relevant"]
    classes = tb.read_and_write(classed) | {classed["update_document_tags"]: "destructive"}
    tb.settings(admin, {tb.CLASSES: classes})
    try:
        refused = tb.click(team.owner, relevant["id"])
        assert refused.status_code == 403, refused.text
        assert "classed destructive" in refused.json()["message"], refused.text
        now = tb.page_ok(team.owner, coding.file_id)
        shown = tb.buttons_of(now, _row(now, PRICING))
        assert shown["Relevant"]["enabled"] is False and shown["Relevant"]["class"] == "destructive"
    finally:
        tb.settings(admin, {tb.CLASSES: tb.read_and_write(classed)})
    assert ok(tb.click(team.owner, relevant["id"]))["status"] == "done"
    ok(tb.click(team.owner, relevant["id"]))


def test_a_tool_switched_off_for_buttons_is_refused_until_switched_on(
    admin: Person, team: Team, coding: Coding, classed: dict[str, str]
) -> None:
    """TB7: an administrator switches a tool off for buttons: its buttons show disabled
    with the reason and a click is refused; switched on again, the click runs."""
    view = tb.page_ok(team.owner, coding.file_id)
    native = tb.buttons_of(view, _row(view, MINUTES))["View native"]
    tb.settings(admin, {tb.DISABLED: [classed["get_document_binary"]]})
    try:
        now = tb.page_ok(team.owner, coding.file_id)
        shown = tb.buttons_of(now, _row(now, MINUTES))
        assert shown["View native"]["enabled"] is False, shown["View native"]
        assert "switched off" in shown["View native"]["reason"], shown["View native"]
        assert shown["Relevant"]["enabled"] is True
        refused = tb.click(team.owner, native["id"])
        assert refused.status_code == 403 and "switched off" in refused.text, refused.text
        assert tb.tool_classes(admin)[classed["get_document_binary"]]["switched_off"] is True
    finally:
        tb.settings(admin, {tb.DISABLED: []})
    assert ok(tb.click(team.owner, native["id"]))["status"] == "done"


def _set(person: Person, set_id: str) -> dict[str, Any]:
    found: dict[str, Any] = ok(person.browser.get(f"/buttons/api/sets/{set_id}"))["set"]
    return found


def _choose(person: Person, set_id: str, options: list[str]) -> Any:
    return person.browser.post(f"/buttons/api/{set_id}/choose", json={"options": options})


def test_reply_buttons_lock_after_one_choice_and_a_member_may_choose(
    stack: Stack, team: Team, coding: Coding
) -> None:
    """TB10, TB11: a reply set allows one choice and then locks for everyone; the
    Contributor of the shared conversation chooses and sends it as their message; the
    Read-only member cannot choose; a multi-select set takes several; a set in an older
    message locks once the conversation moves on; a non-member cannot see a set."""
    single = {
        "reply": {
            "options": [
                {"id": "next-batch", "label": "Show the next batch"},
                {"id": "stop", "label": "Stop here"},
            ]
        }
    }
    _answer, set_id = tb.add_buttons(stack, team.owner, coding.conv, single)
    assert set_id is not None, _answer
    seen = _set(team.contributor, set_id)["reply"]
    assert seen["can_choose"] is True and seen["locked"] is False, seen
    assert _set(team.viewer, set_id)["reply"]["can_choose"] is False
    assert _choose(team.viewer, set_id, ["stop"]).status_code == 403
    assert team.outsider.browser.get(f"/buttons/api/sets/{set_id}").status_code == 404
    chosen = ok(_choose(team.contributor, set_id, ["next-batch"]))
    assert chosen["message"] == "Show the next batch", chosen
    assert chosen["set"]["reply"]["locked"] is True and chosen["set"]["reply"]["chosen"] == [
        "next-batch"
    ]
    again = _choose(team.owner, set_id, ["stop"])
    assert again.status_code == 409, again.text
    assert _set(team.owner, set_id)["reply"]["chosen_by_me"] is False
    marker = f"reply-{time.time_ns()}"
    since = time.time()
    turn(team.contributor, coding.conv, f"{chosen['message']} {marker} [[tokens 2]]")
    sent = [r for r in chats_since(stack, since) if marker in r["user"]]
    assert sent and "next-batch" in sent[0]["context"], sent[0]["context"][-2000:]

    many = {
        "reply": {
            "multi_select": True,
            "options": [
                {"id": "relevant", "label": "Relevant"},
                {"id": "privileged", "label": "Privileged"},
                {"id": "hot", "label": "Hot"},
            ],
        }
    }
    _answer, multi = tb.add_buttons(stack, team.owner, coding.conv, many)
    assert multi is not None and _set(team.owner, multi)["reply"]["multi_select"] is True
    picked = ok(_choose(team.owner, multi, ["relevant", "hot"]))
    assert picked["message"] == "Relevant, Hot", picked

    _answer, older = tb.add_buttons(stack, team.owner, coding.conv, single)
    assert older is not None and _set(team.owner, older)["reply"]["locked"] is False
    turn(team.owner, coding.conv, "Carry on. [[tokens 2]]")
    stale = _set(team.owner, older)["reply"]
    assert stale["locked"] is True and stale["chosen"] == [], stale
    assert _choose(team.owner, older, ["stop"]).status_code == 409


# -- scope 3: the click note --------------------------------------------------------------


def test_the_next_turn_is_told_what_the_clicks_did(
    stack: Stack, team: Team, coding: Coding
) -> None:
    """TB13: clicks never start a turn; the next message's turn context carries SPARK's
    record of the clicks since the last reply (toggles with the document ids, opens and
    the bulk tag), the other member's clicks named as theirs; the turn after that is not
    told again."""
    view = tb.page_ok(team.owner, coding.file_id)
    row = _row(view, "Warehouse inspection report")  # DOC-005
    before = len(chats_since(stack, 0))
    relevant = tb.buttons_of(view, row)["Relevant"]
    ok(tb.click(team.owner, relevant["id"]))
    ok(tb.click(team.owner, tb.buttons_of(view, row)["View native"]["id"]))
    ok(tb.click(team.contributor, tb.buttons_of(view, row)["Privileged"]["id"]))
    assert len(chats_since(stack, 0)) == before, "a click started a turn"

    marker = f"note-{time.time_ns()}"
    since = time.time()
    turn(team.owner, coding.conv, f"What did I code? {marker} [[tokens 2]]")
    sent = [r for r in chats_since(stack, since) if marker in r["user"]]
    context = sent[0]["context"]
    assert "## SPARK's record of button clicks since your last reply" in context, context
    assert 'The user turned "Relevant" on' in context and "DOC-005" in context, context
    assert 'clicked "View native"' in context, context
    assert 'Another member turned "Privileged" on' in context, context
    assert len(context) < 4000

    marker = f"note-{time.time_ns()}"
    since = time.time()
    turn(team.owner, coding.conv, f"And now? {marker} [[tokens 2]]")
    sent = [r for r in chats_since(stack, since) if marker in r["user"]]
    assert "record of button clicks" not in sent[0]["context"], sent[0]["context"]


# -- scope 5: the skill -------------------------------------------------------------------

SKILL = "tables-and-buttons"
SKILLS_OFF = "skills.disabled_builtin"


def _system(stack: Stack, person: Person, conv: int) -> str:
    marker = f"skill-{time.time_ns()}"
    since = time.time()
    turn(person, conv, f"{marker} [[tokens 2]]")
    sent = [r for r in chats_since(stack, since) if marker in r["user"]]
    assert sent, "the turn never reached the model"
    return str(sent[0]["system"])


def test_the_skill_is_offered_switched_off_by_an_administrator_and_on_again(
    stack: Stack, admin: Person, team: Team, model_id: str
) -> None:
    """TB14: the built-in tables-and-buttons skill is offered to a User and loads; an
    administrator switches it off for the instance and it is neither offered nor loaded,
    on either replica's list; switched on again it is offered and loads."""
    from tests.live.live_helpers import offers_skill, tool_records

    conv = new_conversation(team.owner, model_id, f"Skill {stack.run}")
    assert offers_skill(_system(stack, team.owner, conv), SKILL)
    _e, _first, follow = tool_records(
        stack, team.owner, conv, "Load it.", "use_skill", {"skill_name": SKILL}
    )
    assert "is loaded" in follow["last"] and "# Tables and buttons" in follow["system"], follow[
        "last"
    ]
    tb.settings(admin, {SKILLS_OFF: [SKILL]})
    try:
        for url in (stack.base_url, stack.web2_url):

            def off(url: str = url) -> bool:
                listed = ok(team.owner.browser.on(url).get("/skills/api/list"))
                skill = next(s for s in listed["skills"] if s["name"] == SKILL)
                return SKILL in listed["switched_off"] and skill["instance_enabled"] is False

            wait_for(off, 60, f"{SKILL} switched off on {url}")
        fresh = new_conversation(team.owner, model_id, f"Skill off {stack.run}")
        system = _system(stack, team.owner, fresh)
        assert not offers_skill(system, SKILL), "a switched-off skill was offered"
        assert offers_skill(system, "charts"), system[-3000:]
        _e, _first, follow = tool_records(
            stack, team.owner, fresh, "Load it.", "use_skill", {"skill_name": SKILL}
        )
        assert "is loaded" not in follow["last"], follow["last"]
        assert "# Tables and buttons" not in follow["system"]
    finally:
        tb.settings(admin, {SKILLS_OFF: []})
    again = new_conversation(team.owner, model_id, f"Skill on {stack.run}")
    assert offers_skill(_system(stack, team.owner, again), SKILL)


# -- scope 6: in a browser ----------------------------------------------------------------


def test_a_coding_table_and_reply_buttons_in_both_themes_at_desktop_and_phone_width(
    stack: Stack, team: Team, coding: Coding
) -> None:
    """TB2, TB6, TB9, TB10: the coding table and a reply set as the chat page draws them,
    in the light and dark themes at desktop and phone width: rows, buttons with their
    toggles' states, the table toolbar, no script error and no sideways scroll at phone
    width; a toggle clicked in the page codes the document; a reply option chosen in
    the page locks the set. Screenshots go to the sandbox."""
    from tests.live.cdp import DESKTOP, PHONE, chromium_session, sign_in

    single = {
        "reply": {
            "options": [
                {"id": "more", "label": "Find more like these"},
                {"id": "done", "label": "That is enough"},
            ]
        }
    }
    _answer, set_id = tb.add_buttons(stack, team.owner, coding.conv, single)
    assert set_id is not None
    shots = stack.sandbox / "browser" / stack.run / "tables-buttons"
    port = int(stack.state["ports"]["web"]) + 63
    ready = (
        "document.querySelectorAll('.spark-table .table-row').length >= 12 && "
        "document.querySelectorAll('.spark-table [data-kind=\"toggle\"][aria-pressed]').length"
        f" >= 24 && document.querySelector('[data-set-id=\"{set_id}\"] [data-option-id]') !== null"
    )
    problems: list[str] = []
    for theme in ("light", "dark"):
        for size_name, size in (("desktop", DESKTOP), ("phone", PHONE)):
            with chromium_session(port, shots / "downloads") as chrome:
                page = chrome.page()
                page.size(*size)
                sign_in(page, team.owner.browser, theme)
                page.navigate(f"{stack.base_url}/chat/{coding.conv}")
                page.wait(
                    f"document.documentElement.getAttribute('data-bs-theme') === '{theme}'",
                    30,
                    f"the {theme} theme",
                )
                page.wait(ready, 120, f"the coding table ({theme}, {size_name})")
                if size_name == "phone":
                    # The panel is a full-screen overlay at phone width: close it, as a
                    # person would, to see the conversation.
                    page.evaluate(
                        "(() => { const p = document.querySelector('#tool-panel');"
                        " if (p && !p.hidden) document.querySelector('#sidecar-close').click();"
                        " })()"
                    )
                page.evaluate(
                    "document.querySelector('.spark-table').scrollIntoView({block: 'start'})"
                )
                headings = page.evaluate(
                    "[...document.querySelectorAll('.spark-table .table-head-row th')]"
                    ".map(t => t.textContent.trim())"
                )
                if "Id" in headings or not any("Title" in h for h in headings):
                    problems.append(f"{theme} {size_name}: headings {headings}")
                if size_name == "phone":
                    wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
                    if wide > 1:
                        problems.append(f"{theme} phone: {wide}px sideways")
                page.screenshot(shots / f"coding-table-{theme}-{size_name}.png")
                if (theme, size_name) == ("light", "desktop"):
                    view = tb.page_ok(team.owner, coding.file_id)
                    toggle_id = tb.buttons_of(view, _row(view, "Supplier invoice 1042"))[
                        "Relevant"
                    ]["id"]
                    selector = f'[data-button-id="{toggle_id}"]'
                    page.wait(
                        f"document.querySelector('{selector}').getAttribute('aria-pressed')"
                        " === 'false'",
                        30,
                        "the toggle's state",
                    )
                    page.evaluate(
                        f"document.querySelector('{selector}')"
                        ".scrollIntoView({block: 'center', inline: 'center'})"
                    )
                    page.screenshot(shots / f"coding-table-{theme}-{size_name}-buttons.png")
                    before = len(tb.calls(stack))
                    page.evaluate(f"document.querySelector('{selector}').click()")
                    page.wait(
                        f"document.querySelector('{selector}').getAttribute('aria-pressed')"
                        " === 'true'",
                        30,
                        "the toggle pressed",
                    )
                    writes = [
                        c for c in tb.calls(stack)[before:] if c["tool"] == "update_document_tags"
                    ]
                    assert writes == [
                        {
                            "tool": "update_document_tags",
                            "arguments": {
                                "document_id": "DOC-006",
                                "tags": ["invoice", "relevant"],
                            },
                        }
                    ], writes
                    page.screenshot(shots / f"coding-table-{theme}-{size_name}-coded.png")
                if (theme, size_name) == ("dark", "phone"):
                    option = f'[data-set-id="{set_id}"] [data-option-id="done"]'
                    page.evaluate(
                        f"document.querySelector('{option}').scrollIntoView({{block: 'center'}})"
                    )
                    page.screenshot(shots / f"reply-buttons-{theme}-{size_name}.png")
                    page.evaluate(f"document.querySelector('{option}').click()")
                    page.wait(
                        f"document.querySelector('{option}').classList.contains('chosen')",
                        60,
                        "the reply chosen",
                    )
                    page.screenshot(shots / f"reply-buttons-{theme}-{size_name}-chosen.png")
                errors = page.errors()
                if errors:
                    problems.append(f"{theme} {size_name}: {errors}")
    assert not problems, problems
    assert _set(team.owner, set_id)["reply"]["chosen"] == ["done"]
