"""The used-up plan's banner when a page opens or its model changes, in a real browser (Q147).

A headless Chromium opens harness pages that load the real ``budget.js`` and nothing
else: no turn is sent. The harness answers ``/api/usage/me`` as the server does on a
managed instance (the plan's standing when it is worse than the credits) and the plan
probe as it does for each reader (200 for an administrator, 403 for a User). The banner
must show the exhausted plan and the reader's top-up hint from the page's own refresh:
on load with the chat's connection, on load without one (the debate and panel pages),
and after a model change. The browser is the one :func:`tests.test_preview_renderers.chromium`
finds (``SPARK_TEST_CHROMIUM`` names one). Synthetic standings only.
"""

from __future__ import annotations

import json
import tempfile
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.browser_server import BrowserTestServer
from tests.test_preview_renderers import chromium, start_browser, stop_browser

STATIC = Path(__file__).resolve().parents[1] / "src" / "spark" / "web" / "static"
BROWSER = chromium()
RUN_BUDGET_S = 60
pytestmark = [
    pytest.mark.skipif(BROWSER is None, reason="no Chromium is installed"),
    pytest.mark.timeout(RUN_BUDGET_S * 5 + 60),
]

RESET = "2026-12-31T13:00:00+00:00"  # 00:00 on 1 January 2027, Sydney


def _plan(connection_id: str) -> dict[str, Any]:
    return {
        "kind": "plan",
        "period": "2026-12",
        "connection_id": connection_id,
        "connection": "Example Bedrock",
        "unit": "AUD",
        "available": True,
        "used": "10.5",
        "limit": "10",
        "remaining": "0",
        "percent": 105.0,
        "state": "exceeded",
        "resets_at": RESET,
        "connections": {},
    }


LAB_OK = {
    "period": "2026-12",
    "connection_id": "lab-example",
    "connection": "Example Lab",
    "unit": "credits",
    "used": 1.0,
    "limit": 100.0,
    "remaining": 99.0,
    "percent": 1.0,
    "state": "ok",
    "resets_at": "2027-01-01T00:00:00+00:00",
    "connections": {},
}
#: What /api/usage/me answers, by its connection query ("" is no connection).
ANSWERS = {
    "bedrock-user": _plan("bedrock-user"),
    "bedrock-admin": _plan("bedrock-admin"),
    "lab-example": LAB_OK,
    "": _plan("bedrock-user"),
}
#: Each page: the connection it opens on ("" none), and the one a model change picks.
PAGES = {
    "user_on_load": ("bedrock-user", None),
    "admin_on_load": ("bedrock-admin", None),
    "no_connection_on_load": ("", None),
    "model_change": ("lab-example", "bedrock-user"),
}

PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>banner on load</title></head>
<body><div data-budget-anchor __CONNECTION__></div>
<script src="/static/js/budget.js"></script>
<script>
const change = __CHANGE__;
const sleep = ms => new Promise(r => setTimeout(r, ms));
async function settle(test) {
  for (let i = 0; i < 100; i += 1) { if (test()) return true; await sleep(100); }
  return false;
}
function banner() {
  const el = document.getElementById('budget-banner');
  if (!el) return { text: '', cls: '', links: [] };
  return {
    text: el.textContent, cls: el.className,
    links: [...el.querySelectorAll('a')].map(a => ({ text: a.textContent, href: a.getAttribute('href') })),
  };
}
window.addEventListener('load', async () => {
  const out = {};
  await settle(() => document.getElementById('budget-banner'));
  await sleep(1500);  // the plan probe settles the hint's wording
  out.loaded = banner();
  if (change) {
    await SparkBudget.setConnection(change);
    await settle(() => banner().text.includes('plan'));
    await sleep(1500);
    out.changed = banner();
  }
  await fetch('/report', { method: 'POST', body: JSON.stringify(out) });
});
</script></body></html>"""


class Harness:
    def __init__(self) -> None:
        self.reported = threading.Event()
        self.report: dict[str, Any] = {}
        self.requests: list[tuple[str, str]] = []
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
                else:
                    harness.requests.append(("POST", self.path))
                self._send(204, b"", "text/plain")

            def do_GET(self) -> None:  # noqa: N802
                parts = urlsplit(self.path)
                query = parse_qs(parts.query)
                harness.requests.append(("GET", self.path))
                if parts.path == "/page":
                    opened, change = PAGES[query["name"][0]]
                    page = PAGE.replace(
                        "__CONNECTION__",
                        f'data-budget-connection="{opened}"' if opened else "",
                    ).replace("__CHANGE__", json.dumps(change))
                    self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
                elif parts.path == "/static/js/budget.js":
                    self._send(200, (STATIC / "js" / "budget.js").read_bytes(), "text/javascript")
                elif parts.path == "/api/usage/me":
                    answer = ANSWERS[query.get("connection", [""])[0]]
                    self._send(200, json.dumps(answer).encode("utf-8"), "application/json")
                elif parts.path == "/api/connections/bedrock-admin/plan":
                    self._send(200, b"{}", "application/json")  # the viewer may manage it
                elif parts.path.startswith("/api/connections/") and parts.path.endswith("/plan"):
                    self._send(403, b"{}", "application/json")  # a User without the permission
                else:
                    self._send(404, b"", "text/plain")

        self.server = BrowserTestServer(("127.0.0.1", 0), Handler)
        self.port = int(self.server.server_address[1])
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def run(self, name: str) -> dict[str, Any]:
        self.reported.clear()
        self.requests.clear()
        url = f"http://127.0.0.1:{self.port}/page?name={name}"
        with tempfile.TemporaryDirectory(prefix="spark-onload-", ignore_cleanup_errors=True) as p:
            browser = start_browser(["--window-size=1200,900"], url, profile=Path(p))
            try:
                finished = self.reported.wait(RUN_BUDGET_S)
            finally:
                stop_browser(browser)
        assert finished, f"the harness did not report {name} in {RUN_BUDGET_S} s"
        return {**self.report, "requests": list(self.requests)}

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture(scope="module")
def runs() -> Iterator[dict[str, dict[str, Any]]]:
    harness = Harness()
    try:
        yield {name: harness.run(name) for name in PAGES}
    finally:
        harness.close()


ASK_ADMIN = " Ask your administrator to arrange a top-up."


def _exhausted(banner: dict[str, Any]) -> str:
    text = str(banner["text"]).replace(" ", " ")
    assert "alert-danger" in banner["cls"], banner
    assert text.startswith("You have used your monthly plan on Example Bedrock"), text
    assert "AUD 10.50 of AUD 10.00" in text, text
    return text


class TestOnLoad:
    def test_a_user_sees_the_plan_and_is_told_to_ask_an_administrator(
        self, runs: dict[str, dict[str, Any]]
    ) -> None:
        banner = runs["user_on_load"]["loaded"]
        assert _exhausted(banner).endswith(ASK_ADMIN)
        assert banner["links"] == []

    def test_an_administrator_gets_the_request_a_top_up_link(
        self, runs: dict[str, dict[str, Any]]
    ) -> None:
        banner = runs["admin_on_load"]["loaded"]
        text = _exhausted(banner)
        assert "Ask your administrator" not in text, text
        assert banner["links"] == [
            {"text": "Request a top-up", "href": "/admin/connections#plan=bedrock-admin"}
        ]

    def test_a_page_without_a_connection_shows_the_plan(
        self, runs: dict[str, dict[str, Any]]
    ) -> None:
        assert _exhausted(runs["no_connection_on_load"]["loaded"]).endswith(ASK_ADMIN)

    def test_the_page_asks_about_its_own_connection_and_sends_nothing(
        self, runs: dict[str, dict[str, Any]]
    ) -> None:
        for name, (opened, _change) in PAGES.items():
            asked = [p for m, p in runs[name]["requests"] if p.startswith("/api/usage/me")]
            wanted = f"/api/usage/me?connection={opened}" if opened else "/api/usage/me"
            assert asked[0] == wanted, (name, asked)
            assert not [r for r in runs[name]["requests"] if r[0] == "POST"], name


class TestModelChange:
    def test_no_banner_while_the_credits_are_ok(self, runs: dict[str, dict[str, Any]]) -> None:
        loaded = runs["model_change"]["loaded"]
        assert loaded["text"] == "" and loaded["cls"] == "d-none", loaded

    def test_changing_to_the_used_up_plan_shows_it_with_the_hint(
        self, runs: dict[str, dict[str, Any]]
    ) -> None:
        changed = runs["model_change"]["changed"]
        assert _exhausted(changed).endswith(ASK_ADMIN)
        asked = [p for _m, p in runs["model_change"]["requests"] if p.startswith("/api/usage/me")]
        assert asked[-1] == "/api/usage/me?connection=bedrock-user", asked
