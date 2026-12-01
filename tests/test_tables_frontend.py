"""tables.js under Node, and the table page's static guarantees.

* tables.js (its logic, under Node, in a fixed time zone): file names from titles, the
  table API's page and export URLs (the current view keeps the query, all rows drop it;
  hidden columns only when chosen), the sort cycle (ascending, descending, none), the
  filter for each cell type from its control's value (a date and time filter takes the
  viewer's local day as UTC instants), each cell type as the viewer reads it (markup
  stays the text it is), and the pager's line.
* Cells are text only: tables.js never writes HTML (no innerHTML, outerHTML,
  insertAdjacentHTML or document.write), never makes a link from a cell, and fetches
  nothing but the table API.
* The chat page loads tables.js and its styles; chat.js draws a create_table card with
  it, and the preview pane mounts a table instead of a frame.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.test_preview_frontend import CDN_HOSTS

WEB = Path(__file__).resolve().parents[1] / "src" / "spark" / "web"
JS = WEB / "static" / "js"
TEMPLATES = WEB / "templates"
TABLES_JS = JS / "tables.js"
TABLES_CSS = WEB / "static" / "css" / "tables.css"

NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="Node is not installed")
HOSTILE = '<img src=x onerror="window.__pwned=1">'

_SCRIPT = r"""
const t = require(process.argv[1]);
const hostile = process.argv[2];
const state = { page: 3, size: 25, sort: 'c1', dir: 'desc', filters: { c0: { contains: 'a b' } } };
const text = { key: 'c0', name: 'Title', type: 'text' };
const num = { key: 'c1', name: 'Score', type: 'number', format: { decimals: 1, unit: '%' } };
const money = { key: 'c2', name: 'Cost', type: 'number', format: { decimals: 2, unit: '$', unit_before: true } };
const plain = { key: 'c3', name: 'N', type: 'number' };
const day = { key: 'c4', name: 'Due', type: 'date', format: { style: 'long' } };
const moment = { key: 'c5', name: 'Seen', type: 'datetime' };
const yes = { key: 'c6', name: 'Read', type: 'boolean' };
const tags = { key: 'c7', name: 'Tags', type: 'tags' };
let f = {};
f = t.setFilter(f, text, 'contains', '  draft ');
f = t.setFilter(f, num, 'min', '1,000');
f = t.setFilter(f, num, 'max', 'abc');
f = t.setFilter(f, day, 'from', '2026-11-01');
f = t.setFilter(f, day, 'to', 'soon');
f = t.setFilter(f, moment, 'from', '2026-11-30');
f = t.setFilter(f, moment, 'to', '2026-11-30');
f = t.setFilter(f, yes, 'is', 'no');
f = t.setFilter(f, tags, 'includes', 'legal');
const cleared = t.setFilter(t.setFilter({}, text, 'contains', 'x'), text, 'contains', '');
const opts = { locale: 'en-AU', timeZone: 'Australia/Sydney' };
const out = {
  names: [t.fileName('Reading <list>', 'csv'), t.fileName('', 'xlsx'), t.fileName('a/b:c', 'csv')],
  isTable: [t.isTable({ kind: 'table' }), t.isTable({ kind: 'chart' }), t.isTable(null)],
  state: t.newState(),
  page: t.pageUrl(7, state),
  first: t.pageUrl(7, t.newState()),
  exports: [t.exportUrl(7, state, 'csv', 'current', false), t.exportUrl(7, state, 'xlsx', 'all', true),
            t.exportUrl(7, state, 'evil', 'evil', 0)],
  sorts: [t.nextSort({ sort: null, dir: 'asc' }, 'c1'), t.nextSort({ sort: 'c1', dir: 'asc' }, 'c1'),
          t.nextSort({ sort: 'c1', dir: 'desc' }, 'c1'), t.nextSort({ sort: 'c1', dir: 'desc' }, 'c2')],
  filters: f,
  cleared,
  cells: {
    hostile: t.formatCell(text, hostile, opts),
    link: t.formatCell(text, 'https://example.com/x', opts),
    num: t.formatCell(num, 91.25, opts),
    big: t.formatCell(plain, 1234567.5, opts),
    money: t.formatCell(money, 1234.5, opts),
    nothing: t.formatCell(num, null, opts),
    day: t.formatCell(day, '2026-11-30', opts),
    moment: t.formatCell(moment, '2026-11-30T09:15:00Z', opts),
    yes: t.formatCell(yes, true, opts),
    no: t.formatCell(yes, false, opts),
    tags: t.formatCell(tags, ['a', hostile], opts),
    noTags: t.formatCell(tags, null, opts),
  },
  summaries: [
    t.summary({ total: 5000, matched: 5000, page: 2, size: 50 }),
    t.summary({ total: 5000, matched: 12, page: 1, size: 50 }),
    t.summary({ total: 3, matched: 0, page: 1, size: 50 }),
    t.summary({ total: 0, matched: 0, page: 1, size: 50 }),
  ],
  sizes: [t.HEIGHT, t.PAGE_SIZE],
};
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def node() -> dict[str, Any]:
    if NODE is None:
        pytest.skip("Node is not installed")
    done = subprocess.run(
        [NODE, "-e", _SCRIPT, str(TABLES_JS), HOSTILE],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
        env={**os.environ, "TZ": "Australia/Sydney"},
    )
    result: dict[str, Any] = json.loads(done.stdout)
    return result


@needs_node
def test_file_names_and_kinds(node: dict[str, Any]) -> None:
    assert node["names"] == ["Reading list.csv", "table.xlsx", "a b c.csv"]
    assert node["isTable"] == [True, False, False]
    assert node["state"] == {"page": 1, "size": 50, "sort": None, "dir": "asc", "filters": {}}
    assert node["sizes"] == [360, 50]


@needs_node
def test_the_table_api_urls(node: dict[str, Any]) -> None:
    filters = "%7B%22c0%22%3A%7B%22contains%22%3A%22a+b%22%7D%7D"
    assert node["page"] == f"/tables/api/7/page?page=3&size=25&sort=c1&dir=desc&filters={filters}"
    assert node["first"] == "/tables/api/7/page?page=1&size=50"
    assert node["exports"] == [
        f"/tables/api/7/export?sort=c1&dir=desc&filters={filters}&format=csv&view=current&hidden=0",
        "/tables/api/7/export?format=xlsx&view=all&hidden=1",
        "/tables/api/7/export?format=csv&view=all&hidden=0",
    ]


@needs_node
def test_the_sort_cycle(node: dict[str, Any]) -> None:
    assert node["sorts"] == [
        {"sort": "c1", "dir": "asc"},
        {"sort": "c1", "dir": "desc"},
        {"sort": None, "dir": "asc"},
        {"sort": "c2", "dir": "asc"},
    ]


@needs_node
def test_filters_per_type(node: dict[str, Any]) -> None:
    assert node["filters"] == {
        "c0": {"contains": "draft"},
        "c1": {"min": 1000},
        "c4": {"from": "2026-11-01"},
        # The viewer's local day (Sydney, UTC+11 in November) as UTC instants.
        "c5": {"from": "2026-11-29T13:00:00Z", "to": "2026-11-30T12:59:59Z"},
        "c6": {"is": False},
        "c7": {"includes": "legal"},
    }
    assert node["cleared"] == {}


@needs_node
def test_cells_as_the_viewer_reads_them(node: dict[str, Any]) -> None:
    cells = node["cells"]
    assert cells["hostile"] == HOSTILE
    assert cells["link"] == "https://example.com/x"
    assert cells["num"] == "91.3%"
    assert cells["big"] == "1,234,567.5"
    assert cells["money"] == "$1,234.50"
    assert cells["nothing"] == ""
    assert cells["day"] == "30 November 2026"
    assert cells["moment"].startswith("30 Nov 2026") and "8:15" in cells["moment"]
    assert (cells["yes"], cells["no"]) == ("Yes", "No")
    assert cells["tags"] == ["a", HOSTILE]
    assert cells["noTags"] == []


@needs_node
def test_the_pager_line(node: dict[str, Any]) -> None:
    assert node["summaries"] == [
        "Rows 51 to 100 of 5,000",
        "Rows 1 to 12 of 12 (filtered from 5,000)",
        "No rows match the filters (3 rows in all).",
        "No rows.",
    ]


class TestTextOnly:
    def test_tables_js_never_writes_html(self) -> None:
        text = TABLES_JS.read_text(encoding="utf-8")
        for banned in (
            "innerHTML",
            "outerHTML",
            "insertAdjacentHTML",
            "document.write",
            "eval(",
            "new Function",
            "createContextualFragment",
        ):
            assert banned not in text, banned

    def test_no_cell_is_ever_a_link(self) -> None:
        text = TABLES_JS.read_text(encoding="utf-8")
        assert "element('a'" in text  # the two download links of the toolbar, only
        assert text.count("element('a'") == 1
        assert ".href = exportUrl(" in text
        assert re.findall(r"\.href\s*=\s*([^;]+);", text) == [
            "exportUrl(view.card.file_id, view.state, format, which, hidden)"
        ]

    def test_fetches_only_the_table_api(self) -> None:
        text = TABLES_JS.read_text(encoding="utf-8")
        # The page, the rows' button states, and posts (the bulk route and the buttons
        # click route, through postJson; tests/test_tables_buttons_frontend.py checks
        # every URL tables.js names is the table or buttons API).
        assert re.findall(r"fetch\((\w+)", text) == ["rowsUrl", "url", "pageUrl"]

    def test_no_external_host(self) -> None:
        for path in (TABLES_JS, TABLES_CSS):
            text = path.read_text(encoding="utf-8")
            assert not re.search(r"""(src|href)\s*=\s*["']?(https?:)?//""", text), path.name
            assert not CDN_HOSTS.search(text), path.name


class TestHooks:
    def test_the_chat_page_loads_tables(self) -> None:
        chat = (TEMPLATES / "chat.html").read_text(encoding="utf-8")
        assert '<link rel="stylesheet" href="/static/css/tables.css">' in chat
        assert chat.index("/static/js/preview.js") < chat.index("/static/js/tables.js")
        assert chat.index("/static/js/tables.js") < chat.index("/static/js/chat.js")

    def test_chat_js_draws_a_table_card(self) -> None:
        text = (JS / "chat.js").read_text(encoding="utf-8")
        assert "'create_table'" in text.split("const ARTEFACT_TOOLS", 1)[1].split("\n", 1)[0]
        assert "SparkTables.isTable(card)) return SparkTables.appendCard(card)" in text

    def test_the_pane_mounts_a_table(self) -> None:
        text = (JS / "preview.js").read_text(encoding="utf-8")
        assert "window.SparkTables.mount(card, { inPane: true })" in text
        assert "table: 'Table'" in text and "table: 'bi-table'" in text
