"""The budget banner in a real browser (D391).

``budget.js`` words a plan standing as the plan, in its currency, keeps the credit wording
for credits, and shows every reset in the viewer's own time zone. A headless Chromium
opens a harness page that loads the real script, calls ``SparkBudget.show`` with each
standing and posts the banner's text back. The time zone and locale are fixed for each run
through the DevTools Emulation domain, so the expected text is exact and the same
``resets_at`` reads differently under each zone. The browser is the one
:func:`tests.test_preview_renderers.chromium` finds (``SPARK_TEST_CHROMIUM`` names one).
"""

from __future__ import annotations

import json
import re
import tempfile
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

import pytest

from tests.browser_server import BrowserTestServer
from tests.test_preview_renderers import chromium, start_browser, stop_browser

STATIC = Path(__file__).resolve().parents[1] / "src" / "spark" / "web" / "static"
BROWSER = chromium()
RUN_BUDGET_S = 120
pytestmark = [
    pytest.mark.skipif(BROWSER is None, reason="no Chromium is installed"),
    pytest.mark.timeout(RUN_BUDGET_S + 60),
]

PLAN_RESET = "2026-12-31T13:00:00+00:00"  # 00:00 on 1 January 2027, Sydney
CREDIT_RESET = "2027-01-01T00:00:00+00:00"  # 00:00 UTC on 1 January 2027
PLAN = {
    "kind": "plan",
    "period": "2026-12",
    "connection_id": "bedrock-example",
    "connection": "Example Bedrock",
    "unit": "AUD",
    "resets_at": PLAN_RESET,
}
CREDITS = {
    "period": "2026-12",
    "connection_id": "bedrock-example",
    "connection": "Example Bedrock",
    "unit": "credits",
    "resets_at": CREDIT_RESET,
}
CASES: dict[str, dict[str, Any]] = {
    "plan_warning": PLAN
    | {"used": "410.00", "limit": "500.00", "percent": 82.0, "state": "warning"},
    "plan_exceeded": PLAN
    | {"used": "500.00", "limit": "500.00", "percent": 100.0, "state": "exceeded"},
    "plan_grouped": PLAN
    | {"used": "1234.5", "limit": "10000", "percent": 12.3, "state": "warning"},
    "plan_rounded": PLAN | {"used": "0.145", "limit": "1.005", "percent": 14.4, "state": "warning"},
    # The connection the viewer may manage: the harness answers its plan probe with 200.
    "plan_exceeded_admin": PLAN
    | {
        "connection_id": "bedrock-admin",
        "used": "500.00",
        "limit": "500.00",
        "percent": 100.0,
        "state": "exceeded",
    },
    "plan_warning_admin": PLAN
    | {
        "connection_id": "bedrock-admin",
        "used": "410.00",
        "limit": "500.00",
        "percent": 82.0,
        "state": "warning",
    },
    "plan_refusal": PLAN
    | {
        "used": "500.00",
        "limit": "500.00",
        "percent": 100.0,
        "state": "exceeded",
        "message": "Refused until it resets at 00:00 Sydney time, or 00:00 UTC.",
    },
    "credit_warning": CREDITS | {"used": 85.0, "limit": 100.0, "percent": 85.0, "state": "warning"},
    "credit_exceeded": CREDITS
    | {"used": 100.0, "limit": 100.0, "percent": 100.0, "state": "exceeded"},
    "credit_refusal": CREDITS
    | {
        "used": 100.0,
        "limit": 100.0,
        "percent": 100.0,
        "state": "exceeded",
        "message": "Refused until they reset at 00:00 UTC on 1 January 2027.",
    },
    "message_only": {"state": "exceeded", "message": "Credits used."},
    "ok": CREDITS | {"used": 1.0, "limit": 100.0, "percent": 1.0, "state": "ok"},
}

PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>banner</title></head>
<body><div data-budget-anchor></div><pre id="results">pending</pre>
<script src="/static/js/budget.js"></script>
<script>
const cases = __CASES__;
window.addEventListener('load', async () => {
  const out = { zone: Intl.DateTimeFormat().resolvedOptions().timeZone, banners: {} };
  for (const [name, status] of Object.entries(cases)) {
    await SparkBudget.show(status);
    const el = document.getElementById('budget-banner');
    out.banners[name] = {
      text: el.textContent, cls: el.className, role: el.getAttribute('role'),
      links: [...el.querySelectorAll('a')].map(a => ({ text: a.textContent, href: a.getAttribute('href') })),
    };
  }
  document.getElementById('results').textContent = JSON.stringify(out);
  await fetch('/report', { method: 'POST', body: JSON.stringify(out) });
});
</script></body></html>"""


def _debugger_socket(profile: Path) -> Any:
    import time
    import urllib.request

    from websockets.sync.client import connect

    port = int((profile / "DevToolsActivePort").read_text(encoding="utf-8").splitlines()[0])
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=10) as answer:
            pages = [t for t in json.load(answer) if t.get("type") == "page"]
        if pages:
            return connect(pages[0]["webSocketDebuggerUrl"], max_size=None, open_timeout=30)
        time.sleep(0.1)
    raise AssertionError("the browser opened no tab")


class Harness:
    def __init__(self) -> None:
        page = PAGE.replace("__CASES__", json.dumps(CASES)).encode("utf-8")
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
                path = self.path.split("?", 1)[0]
                if path == "/harness":
                    self._send(200, page, "text/html; charset=utf-8")
                elif path == "/static/js/budget.js":
                    self._send(200, (STATIC / "js" / "budget.js").read_bytes(), "text/javascript")
                elif path == "/api/connections/bedrock-admin/plan":
                    self._send(200, b"{}", "application/json")  # the viewer may manage it
                elif path.startswith("/api/connections/") and path.endswith("/plan"):
                    self._send(403, b"{}", "application/json")  # a user without the permission
                else:
                    self._send(404, b"", "text/plain")  # /api/usage/me: no standing to refresh

        self.server = BrowserTestServer(("127.0.0.1", 0), Handler)
        self.port = int(self.server.server_address[1])
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def run(self, zone: str) -> dict[str, Any]:
        self.reported.clear()
        with tempfile.TemporaryDirectory(prefix="spark-banner-", ignore_cleanup_errors=True) as p:
            profile = Path(p)
            browser = start_browser(["--window-size=1200,900"], "about:blank", profile=profile)
            try:
                with _debugger_socket(profile) as socket:
                    for number, (method, params) in enumerate(
                        [
                            ("Emulation.setTimezoneOverride", {"timezoneId": zone}),
                            ("Emulation.setLocaleOverride", {"locale": "en-AU"}),
                            ("Page.navigate", {"url": f"http://127.0.0.1:{self.port}/harness"}),
                        ],
                        start=9001,
                    ):
                        socket.send(json.dumps({"id": number, "method": method, "params": params}))
                        while json.loads(socket.recv(timeout=30)).get("id") != number:
                            pass
                    finished = self.reported.wait(RUN_BUDGET_S)
            finally:
                stop_browser(browser)
        assert finished, f"the harness did not report in {RUN_BUDGET_S} s"
        return self.report

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture(scope="module")
def runs() -> Iterator[dict[str, dict[str, Any]]]:
    harness = Harness()
    try:
        yield {zone: harness.run(zone) for zone in ("Australia/Perth", "Europe/London", "UTC")}
    finally:
        harness.close()


def _text(runs: dict[str, dict[str, Any]], zone: str, name: str) -> str:
    assert runs[zone]["zone"] == zone
    return str(runs[zone]["banners"][name]["text"]).replace(" ", " ")


def _matches(pattern: str, text: str) -> bool:
    return re.fullmatch(pattern, text, flags=re.IGNORECASE) is not None


PERTH = r"(?:AWST|GMT\+8)"
PLAN_WHEN = {
    "Australia/Perth": rf"31 December 2026 at 9:00 pm \({PERTH}\)",
    "Europe/London": r"31 December 2026 at 1:00 pm \(GMT\)",
    "UTC": r"31 December 2026 at 1:00 pm \(UTC\)",
}
CREDIT_WHEN = {
    "Australia/Perth": rf"1 January 2027 at 8:00 am \({PERTH}\)",
    "Europe/London": r"1 January 2027 at 12:00 am \(GMT\)",
    "UTC": r"1 January 2027 at 12:00 am \(UTC\)",
}
ZONES = list(PLAN_WHEN)
ASK_ADMIN = r"Ask your administrator to arrange a top-up\."


class TestPlanStanding:
    @pytest.mark.parametrize("zone", ZONES)
    def test_a_warning_reads_as_the_plan_in_its_currency(
        self, runs: dict[str, dict[str, Any]], zone: str
    ) -> None:
        text = _text(runs, zone, "plan_warning")
        assert _matches(
            r"You have used 82% of your monthly plan on Example Bedrock "
            r"\(AUD 410\.00 of AUD 500\.00\)\. It resets on " + PLAN_WHEN[zone] + r"\.",
            text,
        ), text

    @pytest.mark.parametrize("zone", ZONES)
    def test_an_exceeded_plan_says_requests_are_refused_until_it_resets(
        self, runs: dict[str, dict[str, Any]], zone: str
    ) -> None:
        text = _text(runs, zone, "plan_exceeded")
        assert _matches(
            r"You have used your monthly plan on Example Bedrock "
            r"\(AUD 500\.00 of AUD 500\.00\)\. New requests on Example Bedrock are refused "
            r"until it resets on " + PLAN_WHEN[zone] + r"\. " + ASK_ADMIN,
            text,
        ), text

    @pytest.mark.parametrize("name", ["plan_warning", "plan_exceeded", "plan_refusal"])
    def test_a_plan_never_says_credits(self, runs: dict[str, dict[str, Any]], name: str) -> None:
        for zone in ZONES:
            assert "credit" not in _text(runs, zone, name).lower()

    def test_money_is_the_servers_decimal_text_with_two_places(
        self, runs: dict[str, dict[str, Any]]
    ) -> None:
        text = _text(runs, "Europe/London", "plan_grouped")
        assert "(AUD 1,234.50 of AUD 10,000.00)" in text, text

    def test_money_is_rounded_as_decimal_never_as_a_float(
        self, runs: dict[str, dict[str, Any]]
    ) -> None:
        # Number(0.145).toFixed(2) is 0.14 and Number(1.005).toFixed(2) is 1.00.
        text = _text(runs, "Europe/London", "plan_rounded")
        assert "(AUD 0.15 of AUD 1.01)" in text, text

    def test_a_refusal_message_does_not_replace_the_banners_own_local_time(
        self, runs: dict[str, dict[str, Any]]
    ) -> None:
        text = _text(runs, "Australia/Perth", "plan_refusal")
        assert "UTC" not in text and "Sydney" not in text, text
        assert re.search(PLAN_WHEN["Australia/Perth"], text, flags=re.IGNORECASE), text


class TestTopUpHint:
    """An exhausted plan says how to get going again: the server's refusal wording, no time."""

    def test_an_exceeded_plan_asks_an_ordinary_user_to_ask_an_administrator(
        self, runs: dict[str, dict[str, Any]]
    ) -> None:
        banner = runs["Europe/London"]["banners"]["plan_exceeded"]
        text = _text(runs, "Europe/London", "plan_exceeded")
        assert text.endswith(" Ask your administrator to arrange a top-up."), text
        assert banner["links"] == []

    def test_the_hint_has_no_time_in_it(self, runs: dict[str, dict[str, Any]]) -> None:
        text = _text(runs, "Europe/London", "plan_exceeded")
        hint = text.split("(GMT).", 1)[1]
        assert not re.search(r"\d", hint) and "UTC" not in hint, hint

    def test_someone_who_may_request_a_top_up_gets_a_link_to_the_plan(
        self, runs: dict[str, dict[str, Any]]
    ) -> None:
        for zone in ZONES:
            banner = runs[zone]["banners"]["plan_exceeded_admin"]
            assert banner["links"] == [
                {"text": "Request a top-up", "href": "/admin/connections#plan=bedrock-admin"}
            ], banner
            text = _text(runs, zone, "plan_exceeded_admin")
            assert "Ask your administrator" not in text, text
            assert text.endswith("Request a top-up"), text

    @pytest.mark.parametrize("name", ["plan_warning", "plan_warning_admin", "plan_grouped"])
    def test_a_warning_shows_no_hint(self, runs: dict[str, dict[str, Any]], name: str) -> None:
        for zone in ZONES:
            text = _text(runs, zone, name)
            assert "top-up" not in text.lower(), text
            assert runs[zone]["banners"][name]["links"] == []

    @pytest.mark.parametrize("name", ["credit_warning", "credit_exceeded", "credit_refusal"])
    def test_credits_never_show_it(self, runs: dict[str, dict[str, Any]], name: str) -> None:
        for zone in ZONES:
            assert "top-up" not in _text(runs, zone, name).lower()
            assert runs[zone]["banners"][name]["links"] == []

    def test_the_refusal_message_never_brings_a_second_hint(
        self, runs: dict[str, dict[str, Any]]
    ) -> None:
        text = _text(runs, "Europe/London", "plan_refusal")
        assert text.lower().count("top-up") == 1, text


class TestCreditStanding:
    @pytest.mark.parametrize("zone", ZONES)
    def test_a_warning_keeps_the_credit_wording(
        self, runs: dict[str, dict[str, Any]], zone: str
    ) -> None:
        text = _text(runs, zone, "credit_warning")
        assert _matches(
            r"You have used 85% of your monthly credits on Example Bedrock "
            r"\(85 of 100 credits\)\. They reset on " + CREDIT_WHEN[zone] + r"\.",
            text,
        ), text

    @pytest.mark.parametrize("zone", ZONES)
    def test_an_exceeded_standing_keeps_the_credit_wording(
        self, runs: dict[str, dict[str, Any]], zone: str
    ) -> None:
        text = _text(runs, zone, "credit_exceeded")
        assert _matches(
            r"You have used your monthly credits on Example Bedrock \(100 of 100 credits\)\. "
            r"New requests on Example Bedrock are refused until they reset on "
            + CREDIT_WHEN[zone]
            + r"\.",
            text,
        ), text

    def test_a_refusal_message_does_not_show_utc_in_another_zone(
        self, runs: dict[str, dict[str, Any]]
    ) -> None:
        text = _text(runs, "Australia/Perth", "credit_refusal")
        assert "UTC" not in text, text
        assert re.search(CREDIT_WHEN["Australia/Perth"], text, flags=re.IGNORECASE), text

    def test_a_message_alone_is_still_shown_as_it_is(self, runs: dict[str, dict[str, Any]]) -> None:
        assert _text(runs, "Europe/London", "message_only") == "Credits used."


class TestResetsFollowTheBrowser:
    @pytest.mark.parametrize("name", ["plan_warning", "plan_exceeded", "credit_warning"])
    def test_the_same_instant_reads_differently_in_each_zone(
        self, runs: dict[str, dict[str, Any]], name: str
    ) -> None:
        texts = {_text(runs, zone, name) for zone in ZONES}
        assert len(texts) == len(ZONES)

    @pytest.mark.parametrize("name", [n for n in CASES if n not in ("message_only", "ok")])
    def test_no_banner_says_utc_unless_the_browser_is_in_utc(
        self, runs: dict[str, dict[str, Any]], name: str
    ) -> None:
        for zone in ("Australia/Perth", "Europe/London"):
            assert "UTC" not in _text(runs, zone, name)
        assert "(UTC)" in _text(runs, "UTC", name)


class TestStructure:
    def test_classes_role_and_hiding_are_unchanged(self, runs: dict[str, dict[str, Any]]) -> None:
        banners = runs["Europe/London"]["banners"]
        assert banners["plan_warning"]["cls"] == "alert alert-warning mb-2 py-2 small"
        assert banners["plan_exceeded"]["cls"] == "alert alert-danger mb-2 py-2 small"
        assert banners["credit_warning"]["cls"] == "alert alert-warning mb-2 py-2 small"
        assert banners["ok"]["cls"] == "d-none" and banners["ok"]["text"] == ""
        assert banners["plan_warning"]["role"] == "status"
