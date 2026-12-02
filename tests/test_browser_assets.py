"""The browser tests never reach the internet.

The pages under test name a few libraries on a CDN (Bootstrap, Bootstrap Icons,
highlight.js) and a stylesheet on Google Fonts. ``start_browser`` answers each of those
URLs from a local copy in ``tests/browser_assets/`` and refuses every other request to a
host that is not this machine, so a slow or failed fetch cannot break a page (wave 42:
"ReferenceError: bootstrap is not defined").

Three checks guard it: every external URL a template or script loads has a local copy (a
template that gains one fails here), each copy has its licence beside it, and a real
browser, with every name but this machine's unresolvable, loads the pages' own URLs and
finds ``bootstrap`` defined.
"""

from __future__ import annotations

import json
import re
import tempfile
import threading
from http.server import BaseHTTPRequestHandler
from typing import Any

import pytest

from tests.browser_server import BrowserTestServer
from tests.test_preview_renderers import (
    ASSETS,
    BROWSER,
    STATIC,
    TEMPLATES,
    asset_manifest,
    start_browser,
    stop_browser,
)

TAG = re.compile(r"<(script|link)\b[^>]*>", re.I | re.S)
ATTRIBUTE = re.compile(r"""\b(src|href)\s*=\s*["'](https?://[^"']+)["']""", re.I)
NOT_LOADED = re.compile(r"""\brel\s*=\s*["'](preconnect|dns-prefetch)["']""", re.I)
IN_STYLE = re.compile(r"""(?:@import\s+(?:url\()?|url\()\s*["']?(https?://[^"')\s]+)""", re.I)


def external_loads(text: str) -> list[tuple[str, str]]:
    """The ``(tag, url)`` of every external resource a template or script loads. A link
    to another page, an ``xmlns`` and a ``preconnect`` hint load nothing."""
    found: list[tuple[str, str]] = []
    for tag in TAG.finditer(text):
        if NOT_LOADED.search(tag.group(0)):
            continue
        for attribute in ATTRIBUTE.finditer(tag.group(0)):
            found.append((tag.group(1).lower(), attribute.group(2)))
    found += [("style", m.group(1)) for m in IN_STYLE.finditer(text)]
    return found


def pages_and_scripts() -> list[Any]:
    paths = sorted(TEMPLATES.rglob("*.html"))
    for suffix in ("*.js", "*.css", "*.html"):
        paths += sorted(
            p for p in STATIC.rglob(suffix) if "vendor" not in p.relative_to(STATIC).parts
        )
    return paths


def all_external_urls() -> dict[str, list[str]]:
    urls: dict[str, list[str]] = {}
    for path in pages_and_scripts():
        for _tag, url in external_loads(path.read_text(encoding="utf-8")):
            urls.setdefault(url.split("?", 1)[0], []).append(path.name)
    return urls


def test_the_scanner_finds_what_a_page_loads_and_nothing_else() -> None:
    page = """
    <link rel="preconnect" href="https://fonts.example.net">
    <link href="https://cdn.example.net/a.css" rel="stylesheet">
    <script src='https://cdn.example.net/b.js'></script>
    <a href="https://example.org/page">a link</a>
    <svg xmlns="http://www.w3.org/2000/svg"></svg>
    <style>@import url("https://cdn.example.net/c.css"); b { background: url(https://x.example.net/d.png) }</style>
    """
    assert external_loads(page) == [
        ("link", "https://cdn.example.net/a.css"),
        ("script", "https://cdn.example.net/b.js"),
        ("style", "https://cdn.example.net/c.css"),
        ("style", "https://x.example.net/d.png"),
    ]


def test_every_external_url_a_page_loads_has_a_local_copy() -> None:
    manifest = asset_manifest()
    urls = all_external_urls()
    assert urls, "the scanner found no external URL: it is not looking at the templates"
    missing = {url: files for url, files in urls.items() if url not in manifest}
    assert not missing, (
        "a page loads an external URL with no local copy; add the exact file to "
        f"tests/browser_assets/ and list it in manifest.json: {missing}"
    )


def test_the_manifest_lists_nothing_a_page_no_longer_loads() -> None:
    # The icon fonts are loaded by the icon stylesheet, not by a template.
    indirect = {url for url in asset_manifest() if "/font/fonts/" in url}
    stale = set(asset_manifest()) - set(all_external_urls()) - indirect
    assert not stale, f"the manifest keeps copies of URLs no page loads: {sorted(stale)}"


def test_every_copy_exists_and_has_its_licence_beside_it() -> None:
    for url, entry in asset_manifest().items():
        copy = ASSETS / entry["file"]
        assert copy.is_file() and (copy.stat().st_size > 0 or entry["licence_file"] is None), url
        if entry["licence_file"] is not None:
            licence = ASSETS / entry["licence_file"]
            assert licence.is_file(), url
            assert ASSETS / copy.relative_to(ASSETS).parts[0] == licence.parent, url
            assert entry["licence"] in {"MIT", "BSD-3-Clause"}, f"{url}: {entry['licence']}"


class Page:
    """Serves a page made of the very URLs the base template loads, plus a probe."""

    def __init__(self) -> None:
        self.reported = threading.Event()
        self.report: dict[str, Any] = {}
        base = (TEMPLATES / "base.html").read_text(encoding="utf-8")
        chat = (TEMPLATES / "chat.html").read_text(encoding="utf-8")
        head = ""
        for tag, url in external_loads(base) + external_loads(chat):
            head += (
                f'<script src="{url}"></script>\n'
                if tag == "script"
                else f'<link rel="stylesheet" href="{url}">\n'
            )
        self.page = (
            f"<!doctype html><html><head>{head}</head><body>"
            '<i class="bi bi-check-circle" id="icon"></i><script>'
            "window.addEventListener('load', async () => {"
            "  let outside = 'reached';"
            "  try { await fetch('https://example.com/'); } catch (e) { outside = 'refused'; }"
            "  await document.fonts.ready;"
            "  const out = {"
            "    bootstrap: typeof bootstrap, modal: typeof (window.bootstrap && bootstrap.Modal),"
            "    hljs: typeof hljs, outside,"
            "    icons: document.fonts.check('16px bootstrap-icons'),"
            "    glyph: getComputedStyle(document.getElementById('icon'), '::before').content,"
            "    grid: getComputedStyle(document.body).getPropertyValue('--bs-body-font-size')"
            "  };"
            "  await fetch('/report', {method: 'POST', body: JSON.stringify(out)});"
            "});</script></body></html>"
        ).encode()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                return None

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                outer.report = json.loads(self.rfile.read(length) or b"{}")
                self.send_response(204)
                self.end_headers()
                outer.reported.set()

            def do_GET(self) -> None:  # noqa: N802
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(outer.page)))
                self.end_headers()
                self.wfile.write(outer.page)

        self.server = BrowserTestServer(("127.0.0.1", 0), Handler)
        self.port = int(self.server.server_address[1])
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.mark.skipif(BROWSER is None, reason="no Chromium is installed")
@pytest.mark.timeout(150)
def test_a_page_loads_with_bootstrap_when_every_other_host_is_blocked() -> None:
    page = Page()
    try:
        with tempfile.TemporaryDirectory(prefix="spark-assets-", ignore_cleanup_errors=True) as p:
            browser = start_browser([], f"http://127.0.0.1:{page.port}/", profile=p)
            try:
                finished = page.reported.wait(90)
                blocked = list(browser.blocked)  # type: ignore[attr-defined]
            finally:
                stop_browser(browser)
    finally:
        page.close()
    assert finished, "the page did not report"
    assert page.report["bootstrap"] == "object"
    assert page.report["modal"] == "function"
    assert page.report["hljs"] == "object"
    assert page.report["icons"] is True
    assert page.report["glyph"] not in ("", "none", "normal")
    # The one request to a host with no local copy was refused, and it was the only one.
    assert page.report["outside"] == "refused"
    assert blocked == ["https://example.com/"]
