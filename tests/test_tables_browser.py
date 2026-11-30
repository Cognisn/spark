"""Tables in a real browser: drawing, sort, filter, paging, downloads, the pane, phone width.

A headless Chromium opens a harness page with the real chat scripts (markdown.js,
main.js, preview.js, charts.js, tables.js and chat.js), the real preview pane and the
real styles. The harness serves ``/tables/api/<id>/page`` and ``/export`` from the real
view and export code (:mod:`spark.tables.view`, :mod:`spark.tables.export`) over a
stored table of 120 rows with every cell type, and the page reports back on the real
clock.

* A card arrives through chat.js from the history and live, draws at its fixed height
  with a heading per shown column (hidden columns never appear), a filter row and a
  pager; markup in a title, caption, column name, text cell or tag shows as the text it
  is: no element is made from it and nothing runs.
* Choosing a heading sorts on the server (aria-sort follows), a filter narrows every
  row on the server, the pager moves through pages.
* The downloads link the export with the current view or all rows, hidden columns only
  when chosen, named from the title; the arrow keys move along the toolbar.
* Open in preview draws the table full size in the pane (no frame); at phone width the
  pane is the full-screen overlay.

The light and dark screenshots for the session summary are taken with
``python -m tests.test_tables_browser <output folder>``.
"""

from __future__ import annotations

import json
import mimetypes
import re
import sys
import tempfile
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from jinja2 import Environment, FileSystemLoader

from spark.tables.artefact import StoredTable, new_table
from spark.tables.export import csv_bytes, xlsx_bytes
from spark.tables.snapshot import coerce_rows
from spark.tables.validate import validate
from spark.tables.view import ViewRefused, matching, page_payload, parse_query
from tests.browser_server import BrowserTestServer
from tests.test_preview_renderers import BROWSER, stop_browser

WEB = Path(__file__).resolve().parents[1] / "src" / "spark" / "web"
STATIC = WEB / "static"
TEMPLATES = WEB / "templates"
RUN_BUDGET_S = 300
HOSTILE = '<img src=x onerror="window.__pwned=1">'

pytestmark = [
    pytest.mark.skipif(BROWSER is None, reason="no Chromium is installed"),
    pytest.mark.timeout(2 * RUN_BUDGET_S + 60),
]

TAGS = ["legal", "finance", "urgent", "draft"]


def stored_table() -> StoredTable:
    columns = [
        {"name": "Title", "type": "text"},
        {"name": "Pages", "type": "number", "format": {"decimals": 0, "unit": "pp"}},
        {"name": "Published", "type": "date"},
        {"name": "Seen", "type": "datetime"},
        {"name": "Read", "type": "boolean"},
        {"name": "Tags", "type": "tags"},
        {"name": HOSTILE, "type": "text"},
        {"name": "Document id", "type": "text", "hidden": True},
    ]
    rows: list[list[Any]] = []
    for n in range(120):
        rows.append(
            [
                f"Report {n:03d}",
                (n * 37) % 500,
                f"2026-{1 + n % 12:02d}-{1 + n % 28:02d}",
                f"2026-11-{1 + n % 28:02d}T{n % 24:02d}:30:00Z",
                n % 3 == 0,
                [TAGS[n % 4], TAGS[(n + 1) % 4]],
                "plain",
                f"doc-{n:04d}",
            ]
        )
    rows[0][0] = HOSTILE
    rows[0][5] = [HOSTILE, "legal"]
    rows[0][6] = "javascript:alert(1)"
    rows[1][0] = "https://example.com/report"
    spec = validate({"columns": columns, "rows": rows})
    coerced, _, _ = coerce_rows(spec.columns, rows)
    return new_table(
        f"Documents {HOSTILE}", f"Caption {HOSTILE}", spec.columns, coerced, {"kind": "rows"}
    )


PAGE = """<!DOCTYPE html>
<html lang="en" data-bs-theme="{theme}"><head><meta charset="utf-8"><title>tables</title>
<link href="/static/css/cognisn.css" rel="stylesheet">
<link href="/static/css/base.css" rel="stylesheet">
<link href="/static/css/spark.css" rel="stylesheet">
<link rel="stylesheet" href="/static/css/preview.css">
<link rel="stylesheet" href="/static/css/charts.css">
<link rel="stylesheet" href="/static/css/tables.css">
</head><body style="margin:0">
<div style="display:flex;min-height:100vh"><div style="flex:1;min-width:0;padding:8px">
<div id="chat-messages"></div></div>{pane}</div>
<div id="tool-panel" style="display:flex"></div>
<pre id="results" style="display:none">pending</pre>
<script src="/static/vendor/marked/marked.umd.js"></script>
<script src="/static/vendor/dompurify/purify.min.js"></script>
<script src="/static/js/markdown.js"></script>
<script src="/static/js/main.js"></script>
<script src="/static/js/preview.js"></script>
<script src="/static/js/charts.js"></script>
<script src="/static/js/tables.js"></script>
<script src="/static/js/chat.js"></script>
<script>
const CARD = {card};
const MODE = '{mode}';
function wait(check, ms) {{
  return new Promise(resolve => {{
    const start = Date.now();
    (function poll() {{
      let value = null;
      try {{ value = check(); }} catch (err) {{ value = null; }}
      if (value || Date.now() - start > ms) return resolve(value);
      setTimeout(poll, 50);
    }})();
  }});
}}
function line(card) {{ return 'Made.\\n[spark-preview] ' + JSON.stringify(card); }}
function report(out) {{
  document.getElementById('results').textContent = JSON.stringify(out);
  return fetch('/report', {{ method: 'POST', body: JSON.stringify(out) }});
}}
const rowsOf = fig => [...fig.querySelectorAll('tbody tr.table-row')];
const firstTitles = fig => rowsOf(fig).slice(0, 3).map(r => r.children[0].textContent);
async function settled(fig, before) {{
  return wait(() => fig.dataset.drawn && !fig.hasAttribute('aria-busy')
    && JSON.stringify(firstTitles(fig)) !== before, 30000);
}}
(async () => {{
  const out = {{ errors: [] }};
  window.addEventListener('error', e => out.errors.push(String(e.message)));
  try {{
    // History: the card from a stored tool result; then the same table live.
    appendMessage({{ role: 'assistant', content: JSON.stringify([
      {{ type: 'text', text: 'Here it is.' }},
      {{ type: 'tool_use', id: 'u1', name: 'create_table', input: {{}} }}]) }});
    appendMessage({{ role: 'user', content: '[TOOL_RESULTS]' + JSON.stringify([
      {{ type: 'tool_result', tool_use_id: 'u1', content: line(CARD) }}]) }});
    updateStreamingToolComplete('live', 'create_table', line(CARD), 'success');
    updateStreamingToolComplete('bad', 'create_table', 'The table was not made: no', 'error');
    const figures = () => [...document.querySelectorAll('.table-card')];
    await wait(() => figures().length === 2 && figures().every(f => f.dataset.drawn === 'table'), 60000);
    const fig = figures()[0];
    if (MODE === 'shot') return;
    const scroller = fig.querySelector('.table-scroll');
    out.card = {{
      count: figures().length,
      title: fig.querySelector('.table-card-title').textContent,
      caption: fig.querySelector('.table-card-caption').textContent,
      height: Math.round(scroller.getBoundingClientRect().height),
      scrolls: scroller.scrollHeight > scroller.clientHeight,
      headings: [...fig.querySelectorAll('th.table-head')].map(th => th.textContent.trim()),
      filters: [...fig.querySelectorAll('.table-filter')].map(i => i.dataset.key + ':' + i.dataset.op),
      rows: rowsOf(fig).length,
      first: [...rowsOf(fig)[0].children].map(td => td.textContent),
      firstTags: [...rowsOf(fig)[0].querySelectorAll('.table-tag')].map(s => s.textContent),
      secondRow: rowsOf(fig)[1].dataset.row,
      summary: fig.querySelector('.table-summary').textContent,
      page: fig.querySelector('.table-page-label').textContent,
      toolbar: [...fig.querySelectorAll('.table-action')].map(a => a.dataset.action),
      toolbarRole: fig.querySelector('.table-toolbar').getAttribute('role'),
      hiddenChoice: !fig.querySelector('.table-hidden-choice').hidden,
      images: document.querySelectorAll('#chat-messages img').length,
      links: [...fig.querySelectorAll('tbody a, thead a')].length,
      pwned: !!window.__pwned,
    }};
    out.downloads = [...fig.querySelectorAll('a.table-action')].map(a => ({{
      href: a.getAttribute('href'), name: a.getAttribute('download') }}));

    // Keyboard: the arrow keys move along the toolbar.
    const first = fig.querySelector('.table-action');
    first.focus();
    first.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'ArrowRight', bubbles: true }}));
    out.arrow = document.activeElement.dataset.action || document.activeElement.className;

    // Sort by Pages, then descending.
    let before = JSON.stringify(firstTitles(fig));
    const pages = fig.querySelector('.table-sort[data-key="c1"]');
    pages.focus();
    pages.click();
    await settled(fig, before);
    out.sortAsc = {{ aria: fig.querySelector('th[data-key="c1"]').getAttribute('aria-sort'),
      pages: rowsOf(fig).slice(0, 3).map(r => r.children[1].textContent), focus: document.activeElement === pages }};
    before = JSON.stringify(firstTitles(fig));
    pages.click();
    await settled(fig, before);
    out.sortDesc = {{ aria: fig.querySelector('th[data-key="c1"]').getAttribute('aria-sort'),
      pages: rowsOf(fig).slice(0, 3).map(r => r.children[1].textContent) }};

    // Filter by tag, then by text; the pager line follows.
    before = JSON.stringify(firstTitles(fig));
    const tag = fig.querySelector('.table-filter[data-op="includes"]');
    tag.value = 'URGENT';
    tag.dispatchEvent(new Event('input', {{ bubbles: true }}));
    await settled(fig, before);
    out.tagFilter = {{ summary: fig.querySelector('.table-summary').textContent,
      allTagged: rowsOf(fig).every(r => [...r.querySelectorAll('.table-tag')].some(s => s.textContent === 'urgent')) }};
    out.viewDownload = fig.querySelector('a.table-action[data-action="csv"]').getAttribute('href');
    const choice = fig.querySelector('.table-rows-choice');
    choice.value = 'all';
    choice.dispatchEvent(new Event('change', {{ bubbles: true }}));
    fig.querySelector('.table-hidden-input').click();
    out.allDownload = fig.querySelector('a.table-action[data-action="xlsx"]').getAttribute('href');
    before = JSON.stringify(firstTitles(fig));
    tag.value = '';
    tag.dispatchEvent(new Event('input', {{ bubbles: true }}));
    await settled(fig, before);

    // The pager.
    before = JSON.stringify(firstTitles(fig));
    fig.querySelector('.table-page-next').click();
    await settled(fig, before);
    out.paged = {{ page: fig.querySelector('.table-page-label').textContent,
      summary: fig.querySelector('.table-summary').textContent,
      prevEnabled: !fig.querySelector('.table-page-prev').disabled }};

    // Open in preview: the table drawn in the pane, no frame.
    fig.querySelector('.table-action[data-action="open"]').click();
    const paneFig = await wait(() => {{
      const f = document.querySelector('#preview-pane .table-card-pane');
      return f && f.dataset.drawn === 'table' ? f : null;
    }}, 30000);
    const pane = document.getElementById('preview-pane');
    out.pane = paneFig ? {{
      shown: !pane.hidden,
      frames: pane.querySelectorAll('iframe').length,
      rows: rowsOf(paneFig).length,
      toolbar: [...paneFig.querySelectorAll('.table-action')].map(a => a.dataset.action),
      overlay: pane.classList.contains('preview-overlay'),
      viewport: window.innerWidth,
      right: Math.round(pane.getBoundingClientRect().right),
      tab: pane.querySelector('.preview-tab').textContent,
    }} : null;
    out.pwnedAfter = !!window.__pwned;
    out.imagesAfter = document.querySelectorAll('img').length;
  }} catch (err) {{
    out.errors.push(String(err && err.stack || err));
  }}
  await report(out);
}})();
</script></body></html>"""


class Harness:
    def __init__(self, theme: str, mode: str) -> None:
        env = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=True)
        pane = env.get_template("_preview_pane.html").render(conversation={"id": 1})
        table = stored_table()
        card = {
            "file_id": 5,
            "conversation_id": 1,
            "name": "documents.table.json",
            "title": table.title,
            "type": "application/vnd.spark.table+json",
            "kind": "table",
            "size": 10,
        }
        page = PAGE.format(theme=theme, pane=pane, card=json.dumps(card), mode=mode).encode()
        self.reported = threading.Event()
        self.report: dict[str, Any] = {}
        harness = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                return None

            def _send(self, status: int, body: bytes, kind: str) -> None:
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:  # noqa: N802
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.path == "/report":
                    harness.report = json.loads(body)
                    harness.reported.set()
                self._send(204, b"", "text/plain")

            def do_GET(self) -> None:  # noqa: N802
                url = urlparse(self.path)
                params = {k: v[0] for k, v in parse_qs(url.query).items()}
                if url.path == "/harness":
                    self._send(200, page, "text/html; charset=utf-8")
                elif match := re.fullmatch(r"/tables/api/5/(page|export)", url.path):
                    try:
                        if match.group(1) == "page":
                            body = page_payload(table, parse_query(table, params))
                            body["file_id"] = 5
                            self._send(200, json.dumps(body).encode(), "application/json")
                            return
                        rows = matching(table, parse_query(table, params))
                        build = xlsx_bytes if params.get("format") == "xlsx" else csv_bytes
                        data = build(table, rows, include_hidden=params.get("hidden") == "1")
                        self._send(200, data, "application/octet-stream")
                    except ViewRefused as exc:
                        self._send(
                            400, json.dumps({"error": str(exc)}).encode(), "application/json"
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

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _chromium(args: list[str], wait: threading.Event | None, budget: float) -> bool:
    import subprocess

    assert BROWSER is not None
    with tempfile.TemporaryDirectory(prefix="spark-tables-", ignore_cleanup_errors=True) as profile:
        browser = subprocess.Popen(
            [
                BROWSER,
                "--headless",
                "--disable-gpu",
                "--no-first-run",
                "--no-default-browser-check",
                f"--user-data-dir={profile}",
                *args,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            if wait is None:
                browser.wait(timeout=budget)
                return True
            return wait.wait(budget)
        finally:
            stop_browser(browser)


def run_page(theme: str, mode: str, size: str) -> dict[str, Any]:
    harness = Harness(theme, mode)
    try:
        finished = _chromium(
            [f"--window-size={size}", f"http://127.0.0.1:{harness.port}/harness"],
            harness.reported,
            RUN_BUDGET_S,
        )
        assert finished, f"the table harness did not report in {RUN_BUDGET_S} s"
        return harness.report
    finally:
        harness.close()


@pytest.fixture(scope="module")
def desktop() -> Iterator[dict[str, Any]]:
    yield run_page("dark", "desktop", "1400,1000")


@pytest.fixture(scope="module")
def phone() -> Iterator[dict[str, Any]]:
    yield run_page("light", "phone", "390,844")


def test_no_page_errors(desktop: dict[str, Any]) -> None:
    assert desktop["errors"] == []


def test_the_card_draws_from_the_table_api(desktop: dict[str, Any]) -> None:
    card = desktop["card"]
    assert card["count"] == 2  # from the history and live; the error draws nothing
    assert card["height"] == 360 and card["scrolls"] is True
    # A column name is neutralised as a title is: its markup characters are full width.
    assert card["headings"] == [
        "Title",
        "Pages",
        "Published",
        "Seen",
        "Read",
        "Tags",
        HOSTILE.replace("<", "＜").replace(">", "＞"),
    ]
    assert card["filters"] == [
        "c0:contains",
        "c1:min",
        "c1:max",
        "c2:from",
        "c2:to",
        "c3:from",
        "c3:to",
        "c4:is",
        "c5:includes",
        "c6:contains",
    ]
    assert card["rows"] == 50 and card["secondRow"] == "1"
    assert card["summary"] == "Rows 1 to 50 of 120" and card["page"] == "Page 1 of 3"
    assert card["toolbar"] == ["open", "csv", "xlsx"] and card["toolbarRole"] == "toolbar"
    assert card["hiddenChoice"] is True


def test_markup_is_text_in_every_place(desktop: dict[str, Any]) -> None:
    card = desktop["card"]
    assert card["title"] == 'Documents ＜img src=x onerror="window.__pwned=1"＞'
    assert card["caption"] == 'Caption ＜img src=x onerror="window.__pwned=1"＞'
    first = card["first"]
    assert first[0] == HOSTILE and first[6] == "javascript:alert(1)"
    assert card["firstTags"] == [HOSTILE, "legal"]
    assert card["images"] == 0 and card["links"] == 0
    assert card["pwned"] is False and desktop["pwnedAfter"] is False
    assert desktop["imagesAfter"] == 0
    assert "doc-0000" not in json.dumps(desktop["card"])


def test_downloads(desktop: dict[str, Any]) -> None:
    csv, xlsx = desktop["downloads"]
    assert csv["href"] == "/tables/api/5/export?format=csv&view=current&hidden=0"
    assert csv["name"].endswith(".csv") and xlsx["name"].endswith(".xlsx")
    assert "<" not in csv["name"] and "＜" not in csv["name"]
    assert "includes" in desktop["viewDownload"] and "view=current" in desktop["viewDownload"]
    assert desktop["allDownload"] == "/tables/api/5/export?format=xlsx&view=all&hidden=1"


def test_the_arrow_keys_move_along_the_toolbar(desktop: dict[str, Any]) -> None:
    assert desktop["arrow"] == "csv"


def test_sort_on_the_server(desktop: dict[str, Any]) -> None:
    assert desktop["sortAsc"]["aria"] == "ascending" and desktop["sortAsc"]["focus"] is True
    assert desktop["sortAsc"]["pages"] == ["0 pp", "15 pp", "16 pp"]
    assert desktop["sortDesc"]["aria"] == "descending"
    assert desktop["sortDesc"]["pages"] == ["499 pp", "498 pp", "497 pp"]


def test_filter_on_the_server(desktop: dict[str, Any]) -> None:
    assert desktop["tagFilter"]["summary"] == "Rows 1 to 50 of 60 (filtered from 120)"
    assert desktop["tagFilter"]["allTagged"] is True


def test_paging(desktop: dict[str, Any]) -> None:
    assert desktop["paged"]["page"] == "Page 2 of 3"
    assert desktop["paged"]["summary"].startswith("Rows 51 to 100 of 120")
    assert desktop["paged"]["prevEnabled"] is True


def test_open_in_preview_draws_the_table_in_the_pane(desktop: dict[str, Any]) -> None:
    pane = desktop["pane"]
    assert pane is not None and pane["shown"] is True
    assert pane["frames"] == 0 and pane["rows"] == 50
    assert pane["toolbar"] == ["csv", "xlsx"]
    assert pane["overlay"] is False


def test_phone_width(phone: dict[str, Any]) -> None:
    assert phone["errors"] == []
    assert phone["pane"]["overlay"] is True
    assert phone["pane"]["right"] <= phone["pane"]["viewport"]


def screenshots(folder: Path) -> list[Path]:
    """Light and dark screenshots of a drawn table card, for the session summary."""
    folder.mkdir(parents=True, exist_ok=True)
    taken: list[Path] = []
    for theme in ("light", "dark"):
        harness = Harness(theme, "shot")
        try:
            target = folder / f"tables-{theme}.png"
            _chromium(
                [
                    "--window-size=1100,900",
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
