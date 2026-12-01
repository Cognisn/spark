"""A coding table in a real browser: buttons in rows, states, clicks, ticked rows and the
table-level button (TB4 to TB12).

A headless Chromium opens a harness page with the real buttons.js, tables.js and styles.
The harness serves a stored table of 80 documents (``/tables/api/5/page`` from the real
view code), each row with Open PDF and a toggle per tag (Relevant, Privileged), the
rows endpoint, the bulk endpoint and the buttons click route over synthetic tags, and
records every request.

* Each row's buttons are drawn in its cell; once the page is drawn, the states of the
  rows on screen (and only those) are read in one request, and shown.
* A click turns the toggle on and reads that row again now: the state and the tags
  column it refreshes change in place. A failed click shows its notice and leaves the
  state as it was.
* Sorting keeps each row's buttons with that row.
* The arrow keys move between the grid's buttons; hover and focus show what a button
  does.
* Ticking two rows offers "Ticked rows (2)"; the table button asks once with the count
  and confirms through the buttons click route with the token alone.
* A Read-only member sees the write buttons disabled with the reason, and can still
  open documents.

The light and dark screenshots of a coding table, at desktop and phone width, are
taken with ``python -m tests.test_tables_buttons_browser <output folder>``.
"""

from __future__ import annotations

import json
import mimetypes
import re
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from spark.tables.artefact import StoredTable, new_table
from spark.tables.snapshot import coerce_rows
from spark.tables.validate import validate
from spark.tables.view import matching, page_payload, parse_query
from tests.browser_server import BrowserTestServer
from tests.test_preview_renderers import BROWSER
from tests.test_tables_browser import _chromium

WEB = Path(__file__).resolve().parents[1] / "src" / "spark" / "web"
STATIC = WEB / "static"
RUN_BUDGET_S = 300
ROWS = 80
BULK_ID = "bulkSaved0001AbCdEfGh"

pytestmark = [
    pytest.mark.skipif(BROWSER is None, reason="no Chromium is installed"),
    pytest.mark.timeout(3 * RUN_BUDGET_S + 60),
]


def button_id(kind: str, n: int) -> str:
    return f"{kind}{n:03d}AbCdEfGhIjKlMn"


def coding_table() -> StoredTable:
    columns = [
        {"name": "Title", "type": "text"},
        {"name": "Tags", "type": "tags"},
        {"name": "Document id", "type": "text", "hidden": True},
        {
            "name": "Code",
            "type": "buttons",
            "buttons": [
                {"kind": "open", "label": "Open PDF"},
                {"kind": "toggle", "label": "Relevant"},
                {"kind": "toggle", "label": "Privileged"},
            ],
            "tags_column": "Tags",
        },
    ]
    rows = [
        [
            f"Memo {n:03d} about the supplier contract",
            [],
            f"doc-{n}",
            [button_id("o", n), button_id("r", n), button_id("p", n)],
        ]
        for n in range(1, ROWS + 1)
    ]
    table_buttons = [
        {
            "kind": "action",
            "label": "Tag as reviewed",
            "call": {
                "tool": "update_document_tags",
                "arguments": {"document_ids": {"$column": "Document id"}, "tags": ["reviewed"]},
            },
            "targets": "document_ids",
        }
    ]
    spec = validate({"columns": columns, "rows": rows, "table_buttons": table_buttons})
    coerced, _, _ = coerce_rows(spec.columns, rows)
    return new_table(
        "Supplier documents to code",
        "Open each document and code it with the tags.",
        spec.columns,
        coerced,
        {"kind": "rows"},
        buttons_set="SetAbCdEfGhIjKlMnOpQr",
        table_buttons=spec.table_buttons,
    )


PAGE = """<!DOCTYPE html>
<html lang="en" data-bs-theme="{theme}"><head><meta charset="utf-8"><title>coding</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<link href="/static/css/cognisn.css" rel="stylesheet">
<link href="/static/css/base.css" rel="stylesheet">
<link href="/static/css/spark.css" rel="stylesheet">
<link rel="stylesheet" href="/static/css/buttons.css">
<link rel="stylesheet" href="/static/css/tables.css">
</head><body style="margin:0;padding:8px">
<div id="chat-messages" class="chat-messages"></div>
<pre id="results" style="display:none">pending</pre>
<script src="/static/js/buttons.js"></script>
<script src="/static/js/tables.js"></script>
<script>
const MODE = '{mode}';
const CARD = {{ file_id: 5, conversation_id: 1, title: 'Supplier documents to code', kind: 'table' }};
function wait(check, ms) {{
  return new Promise(resolve => {{
    const start = Date.now();
    (function poll() {{
      let value = null;
      try {{ value = check(); }} catch (err) {{ value = null; }}
      if (value || Date.now() - start > ms) return resolve(value);
      setTimeout(poll, 40);
    }})();
  }});
}}
const pause = ms => new Promise(r => setTimeout(r, ms));
function report(out) {{
  document.getElementById('results').textContent = JSON.stringify(out);
  return fetch('/report', {{ method: 'POST', body: JSON.stringify(out) }});
}}
const rowsOf = fig => [...fig.querySelectorAll('tbody tr.table-row')];
const button = (tr, label) => [...tr.querySelectorAll('.spark-button')].find(b => b.textContent === label);
const tags = tr => [...tr.querySelectorAll('td.table-type-tags .table-tag')].map(s => s.textContent);
(async () => {{
  const out = {{ errors: [] }};
  window.addEventListener('error', e => out.errors.push(String(e.message)));
  try {{
    const wrapper = document.createElement('div');
    wrapper.className = 'chat-message-wrapper assistant table-card-wrapper';
    const view = SparkTables.mount(CARD, {{ inPane: false }});
    wrapper.appendChild(view.element);
    document.getElementById('chat-messages').appendChild(wrapper);
    const fig = view.element;
    await wait(() => fig.dataset.drawn === 'table' && rowsOf(fig).length, 30000);
    await wait(() => button(rowsOf(fig)[1], 'Relevant').getAttribute('aria-pressed') === 'true', 10000);
    if (MODE === 'shot') {{
      document.getElementById('results').textContent = 'drawn';
      return;
    }}
    const first = rowsOf(fig)[0];
    out.drawn = {{
      rows: rowsOf(fig).length,
      labels: [...first.querySelectorAll('.spark-button')].map(b => b.textContent),
      pressed: rowsOf(fig).slice(0, 3).map(tr => button(tr, 'Relevant').getAttribute('aria-pressed')),
      disabled: [...first.querySelectorAll('.spark-button')].map(b => b.getAttribute('aria-disabled') === 'true'),
      bulk: [...fig.querySelectorAll('.table-bulk-button')].map(b => b.textContent),
      bulkDisabled: fig.querySelector('.table-bulk-button').getAttribute('aria-disabled'),
      bulkTitle: fig.querySelector('.table-bulk-button').title,
      scopes: [...fig.querySelectorAll('.table-bulk-scope option')].map(o => o.textContent),
      ticks: fig.querySelectorAll('tbody .table-tick').length,
      headings: [...fig.querySelectorAll('thead tr.table-head-row th')].map(th => th.textContent.trim()),
    }};
    if (MODE === 'viewer') {{
      const open = button(first, 'Open PDF');
      open.focus();
      out.viewerDetail = document.getElementById(open.getAttribute('aria-describedby')).textContent;
      const relevant = button(first, 'Relevant');
      relevant.focus();
      out.viewerReason = document.getElementById(relevant.getAttribute('aria-describedby')).textContent;
      relevant.click();
      await pause(300);
      await report(out);
      return;
    }}
    // Hover and focus detail.
    const relevant = button(first, 'Relevant');
    relevant.focus();
    const tip = document.getElementById(relevant.getAttribute('aria-describedby'));
    out.detail = {{ text: tip.textContent, shown: !tip.hidden }};
    // The arrow keys across the grid.
    relevant.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'ArrowDown', bubbles: true }}));
    out.down = document.activeElement === button(rowsOf(fig)[1], 'Relevant');
    document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'ArrowRight', bubbles: true }}));
    out.right = document.activeElement === button(rowsOf(fig)[1], 'Privileged');
    // A click turns it on and the row is read again in place.
    relevant.click();
    await wait(() => tags(rowsOf(fig)[0]).includes('relevant'), 10000);
    out.clicked = {{ pressed: relevant.getAttribute('aria-pressed'), tags: tags(rowsOf(fig)[0]) }};
    // A failed click: its notice, and the state as it was.
    await fetch('/harness/fail', {{ method: 'POST' }});
    const privileged = button(rowsOf(fig)[0], 'Privileged');
    privileged.click();
    await wait(() => privileged.parentNode.querySelector('.spark-button-notice').textContent, 10000);
    await pause(300);
    out.failed = {{ pressed: privileged.getAttribute('aria-pressed'),
      notice: privileged.parentNode.querySelector('.spark-button-notice').textContent,
      tags: tags(rowsOf(fig)[0]) }};
    // Sorting keeps each row's buttons with it.
    const before = rowsOf(fig)[0].children[1].textContent;
    fig.querySelector('.table-sort[data-key="c0"]').click();
    await wait(() => rowsOf(fig)[0].children[1].textContent !== before, 10000);
    fig.querySelector('.table-sort[data-key="c0"]').click();
    await wait(() => rowsOf(fig)[0].children[1].textContent.startsWith('Memo 080'), 10000);
    out.sorted = rowsOf(fig).map(tr => {{
      const n = tr.children[1].textContent.slice(5, 8);
      return [...tr.querySelectorAll('.spark-button')].every(b => b.dataset.buttonId.slice(1, 4) === n);
    }});
    out.sortedFirst = rowsOf(fig)[0].children[1].textContent;
    // Tick two rows and act on them.
    const ticks = [...fig.querySelectorAll('tbody .table-tick')];
    ticks[0].click();
    ticks[2].click();
    const scope = fig.querySelector('.table-bulk-scope');
    scope.value = 'selected';
    scope.dispatchEvent(new Event('change', {{ bubbles: true }}));
    out.scopeLabel = scope.options[scope.selectedIndex].textContent;
    const bulk = fig.querySelector('.table-bulk-button');
    out.bulkEnabled = bulk.getAttribute('aria-disabled');
    bulk.click();
    await wait(() => !fig.querySelector('.table-bulk-confirm').hidden, 10000);
    const confirm = fig.querySelector('.table-bulk-confirm');
    out.confirm = {{ text: confirm.textContent, focus: document.activeElement.textContent }};
    document.activeElement.click();
    await wait(() => fig.querySelector('.table-bulk-status').textContent === 'Done.', 10000);
    await wait(() => tags(rowsOf(fig)[0]).includes('reviewed'), 10000);
    out.bulkDone = {{ status: fig.querySelector('.table-bulk-status').textContent,
      first: tags(rowsOf(fig)[0]), third: tags(rowsOf(fig)[2]), second: tags(rowsOf(fig)[1]) }};
  }} catch (err) {{
    out.errors.push(String(err && err.stack || err));
  }}
  await report(out);
}})();
</script></body></html>"""


class Harness:
    def __init__(self, theme: str, mode: str) -> None:
        table = coding_table()
        page = PAGE.format(theme=theme, mode=mode).encode()
        viewer = mode == "viewer"
        self.reported = threading.Event()
        self.report: dict[str, Any] = {}
        self.requests: list[dict[str, Any]] = []
        self.tags: dict[int, list[str]] = {n: [] for n in range(1, ROWS + 1)}
        self.tags[2] = ["relevant"]
        self.fail = False
        self.pending: list[int] = []
        harness = self

        def doc(button: str) -> int:
            return int(button[1:4])

        def view(kind: str, n: int) -> dict[str, Any]:
            label = {"o": "Open PDF", "r": "Relevant", "p": "Privileged"}[kind]
            write = kind != "o"
            refused = viewer and write
            return {
                "id": button_id(kind, n),
                "kind": "open" if kind == "o" else "toggle",
                "label": label,
                "class": "write" if write else "read",
                "count": 1,
                "enabled": not refused,
                "reason": "Read-only members can use read buttons only." if refused else "",
                "detail": {
                    "tool": "update_document_tags" if write else "get_document_binary",
                    "target": f"doc-{n}",
                    "change": (
                        f"adds or removes {label.lower()} in tags"
                        if write
                        else "opens the document in the preview pane"
                    ),
                },
            }

        def states(n: int) -> dict[str, str]:
            on = harness.tags[n]
            return {
                button_id("r", n): "on" if "relevant" in on else "off",
                button_id("p", n): "on" if "privileged" in on else "off",
            }

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                return None

            def _send(self, status: int, body: Any, kind: str = "application/json") -> None:
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self) -> None:  # noqa: N802
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                body = json.loads(raw) if raw else {}
                harness.requests.append({"method": "POST", "path": self.path, "body": body})
                if self.path == "/report":
                    harness.report = body
                    harness.reported.set()
                    self._send(204, b"", "text/plain")
                elif self.path == "/harness/fail":
                    harness.fail = True
                    self._send(204, b"", "text/plain")
                elif self.path == "/tables/api/5/bulk":
                    harness.pending = [r + 1 for r in body.get("rows", [])]
                    count = len(harness.pending)
                    self._send(
                        200,
                        {
                            "status": "confirm",
                            "message": f"This changes {count} items. Confirm to go ahead.",
                            "confirmation": {"token": "tok-1", "count": count, "expires_in": 300},
                            "count": count,
                            "button": BULK_ID,
                        },
                    )
                elif match := re.fullmatch(r"/buttons/api/([A-Za-z0-9_-]+)/click", self.path):
                    found = match.group(1)
                    if found == BULK_ID:
                        for n in harness.pending:
                            harness.tags[n] = sorted({*harness.tags[n], "reviewed"})
                        self._send(200, {"status": "done", "message": "", "result": ""})
                        return
                    n, kind = doc(found), found[0]
                    tag = {"r": "relevant", "p": "privileged"}.get(kind)
                    if viewer or tag is None:
                        self._send(
                            403,
                            {
                                "status": "refused",
                                "message": "Read-only members can use read buttons only.",
                            },
                        )
                        return
                    current = "on" if tag in harness.tags[n] else "off"
                    if harness.fail:
                        harness.fail = False
                        self._send(
                            200,
                            {
                                "status": "failed",
                                "message": "Not changed: the server is down",
                                "state": current,
                            },
                        )
                        return
                    if current == "on":
                        harness.tags[n] = [t for t in harness.tags[n] if t != tag]
                    else:
                        harness.tags[n] = [*harness.tags[n], tag]
                    self._send(
                        200,
                        {
                            "status": "done",
                            "message": "",
                            "state": "off" if current == "on" else "on",
                        },
                    )
                else:
                    self._send(404, b"", "text/plain")

            def do_GET(self) -> None:  # noqa: N802
                url = urlparse(self.path)
                params = {k: v[0] for k, v in parse_qs(url.query).items()}
                if url.path == "/harness":
                    self._send(200, page, "text/html; charset=utf-8")
                    return
                if url.path.startswith("/tables/") or url.path.startswith("/buttons/"):
                    harness.requests.append({"method": "GET", "path": url.path, "params": params})
                if url.path == "/tables/api/5/page":
                    body = page_payload(table, parse_query(table, params))
                    for row in body["rows"]:
                        n = row["row"] + 1
                        row["cells"][1] = list(harness.tags[n])
                        row["cells"][2] = [view(k, n) for k in ("o", "r", "p")]
                    body["file_id"] = 5
                    body["table_buttons"] = [
                        {
                            "index": 0,
                            "label": "Tag as reviewed",
                            "class": "write",
                            "scopes": ["selected", "view", "all"],
                            "enabled": not viewer,
                            "reason": (
                                "Read-only members can use read buttons only." if viewer else ""
                            ),
                            "detail": {
                                "tool": "update_document_tags",
                                "target": "the Document id of each row chosen",
                                "change": 'tags: ["reviewed"]',
                            },
                            "counts": {"view": body["matched"], "all": len(table.rows)},
                        }
                    ]
                    self._send(200, body)
                elif url.path == "/tables/api/5/rows":
                    wanted = [int(r) for r in params.get("rows", "").split(",") if r]
                    self._send(
                        200,
                        {
                            "file_id": 5,
                            "rows": [
                                {
                                    "row": r,
                                    "states": states(r + 1),
                                    "tags": {"c1": harness.tags[r + 1]},
                                }
                                for r in wanted
                            ],
                        },
                    )
                elif url.path.startswith("/static/"):
                    target = (STATIC / url.path[len("/static/") :]).resolve()
                    if not target.is_file() or STATIC.resolve() not in target.parents:
                        self._send(404, b"", "text/plain")
                        return
                    kind = (
                        "text/javascript"
                        if target.suffix in (".js", ".mjs")
                        else mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                    )
                    self._send(200, target.read_bytes(), kind)
                else:
                    self._send(404, b"", "text/plain")

        self.server = BrowserTestServer(("127.0.0.1", 0), Handler)
        self.port = int(self.server.server_address[1])
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.matching = matching

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def run_page(theme: str, mode: str, size: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    harness = Harness(theme, mode)
    try:
        finished = _chromium(
            [f"--window-size={size}", f"http://127.0.0.1:{harness.port}/harness"],
            harness.reported,
            RUN_BUDGET_S,
        )
        assert finished, f"the coding table harness did not report in {RUN_BUDGET_S} s"
        return harness.report, list(harness.requests)
    finally:
        harness.close()


@pytest.fixture(scope="module")
def desktop() -> Iterator[tuple[dict[str, Any], list[dict[str, Any]]]]:
    yield run_page("dark", "desktop", "1400,1000")


@pytest.fixture(scope="module")
def viewer() -> Iterator[tuple[dict[str, Any], list[dict[str, Any]]]]:
    yield run_page("light", "viewer", "390,844")


def rows_reads(requests: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [
        (r["params"]["rows"], r["params"]["fresh"])
        for r in requests
        if r["method"] == "GET" and r["path"] == "/tables/api/5/rows"
    ]


def test_no_page_errors(desktop: Any) -> None:
    assert desktop[0]["errors"] == []


def test_each_row_draws_its_buttons(desktop: Any) -> None:
    drawn = desktop[0]["drawn"]
    assert drawn["rows"] == 50 and drawn["ticks"] == 50
    assert drawn["labels"] == ["Open PDF", "Relevant", "Privileged"]
    assert drawn["pressed"] == ["false", "true", "false"]
    assert drawn["disabled"] == [False, False, False]
    assert drawn["headings"] == ["", "Title", "Tags", "Code"]
    assert drawn["bulk"] == ["Tag as reviewed"]
    assert drawn["bulkDisabled"] == "true"
    assert "Tick the rows to act on first" in drawn["bulkTitle"]
    assert drawn["scopes"] == ["Ticked rows (0)", "Current view (80)", "All rows (80)"]


def test_only_the_rows_on_screen_are_read(desktop: Any) -> None:
    reads = rows_reads(desktop[1])
    assert reads[0] == (",".join(str(r) for r in range(50)), "0")


def test_hover_detail_and_grid_keys(desktop: Any) -> None:
    out = desktop[0]
    assert out["detail"] == {
        "text": "Runs update_document_tags on doc-1: adds or removes relevant in tags",
        "shown": True,
    }
    assert out["down"] is True and out["right"] is True


def test_a_click_refreshes_the_row_in_place(desktop: Any) -> None:
    out, requests = desktop
    assert out["clicked"] == {"pressed": "true", "tags": ["relevant"]}
    clicks = [r for r in requests if r["method"] == "POST" and r["path"].startswith("/buttons/")]
    assert clicks[0] == {
        "method": "POST",
        "path": f"/buttons/api/{button_id('r', 1)}/click",
        "body": {},
    }
    assert ("0", "1") in rows_reads(requests)


def test_a_failed_click_keeps_the_state_with_a_notice(desktop: Any) -> None:
    assert desktop[0]["failed"] == {
        "pressed": "false",
        "notice": "Not changed: the server is down",
        "tags": ["relevant"],
    }


def test_sorting_keeps_the_buttons_with_their_rows(desktop: Any) -> None:
    out = desktop[0]
    assert out["sortedFirst"] == "Memo 080 about the supplier contract"
    assert out["sorted"] and all(out["sorted"])


def test_ticked_rows_confirm_once_with_the_count(desktop: Any) -> None:
    out, requests = desktop
    assert out["scopeLabel"] == "Ticked rows (2)" and out["bulkEnabled"] == "false"
    assert out["confirm"]["text"].startswith("This changes 2 items. Confirm to go ahead.")
    assert out["confirm"]["focus"] == "Confirm (2)"
    bulk = [r for r in requests if r["path"] == "/tables/api/5/bulk"]
    assert bulk == [
        {
            "method": "POST",
            "path": "/tables/api/5/bulk",
            "body": {"button": 0, "scope": "selected", "rows": [77, 79]},
        }
    ]
    confirm = [r for r in requests if r["path"] == f"/buttons/api/{BULK_ID}/click"]
    assert confirm[0]["body"] == {"confirmation": "tok-1"}
    assert out["bulkDone"]["status"] == "Done."
    assert "reviewed" in out["bulkDone"]["first"] and "reviewed" in out["bulkDone"]["third"]
    assert "reviewed" not in out["bulkDone"]["second"]
    fresh = [rows for rows, fresh in rows_reads(requests) if fresh == "1"]
    assert all(len(r.split(",")) <= 10 for r in fresh)


def test_a_read_only_member(viewer: Any) -> None:
    out, requests = viewer
    assert out["errors"] == []
    assert out["drawn"]["disabled"] == [False, True, True]
    assert out["drawn"]["bulkDisabled"] == "true"
    assert "Read-only members can use read buttons only" in out["drawn"]["bulkTitle"]
    assert out["viewerDetail"].startswith("Runs get_document_binary on doc-1")
    assert out["viewerReason"].endswith("Read-only members can use read buttons only.")
    assert not [r for r in requests if r["method"] == "POST" and r["path"].startswith("/buttons/")]


def screenshots(folder: Path) -> list[Path]:
    """A coding table in light and dark, at desktop and phone width."""
    folder.mkdir(parents=True, exist_ok=True)
    taken: list[Path] = []
    for theme in ("light", "dark"):
        for name, size in (("desktop", "1280,860"), ("phone", "390,844")):
            harness = Harness(theme, "shot")
            try:
                target = folder / f"coding-table-{theme}-{name}.png"
                _chromium(
                    [
                        f"--window-size={size}",
                        "--hide-scrollbars",
                        "--virtual-time-budget=15000",
                        f"--screenshot={target}",
                        f"http://127.0.0.1:{harness.port}/harness",
                    ],
                    None,
                    120,
                )
                taken.append(target)
            finally:
                harness.close()
    return taken


if __name__ == "__main__":  # pragma: no cover - run by hand for the screenshots
    for path in screenshots(Path(sys.argv[1])):
        print(path)
