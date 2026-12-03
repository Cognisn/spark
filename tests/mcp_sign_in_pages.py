"""A real browser on the real MCP sign-in pages, with the synthetic authorisation server.

Each person's page is served by a thin server of its own that forwards every request to
that person's signed-in test client (server mode, PostgreSQL), so every page, script and
API answer is the application's own. Two things are the thin server's:

* The authorisation server. The sign-in route answers the synthetic server's address
  (``https://auth.example.com``, never reached over a network); the thin server keeps it
  and hands the page a local stand-in (``/__authorise?n=<i>``) that plays the person
  approving (or refusing) at the authorisation server and sends the window back to the
  real callback, carried by the person's own client and so their binding cookie.
* The person closing the sign-in window: the callback's result page is given a script
  that closes it, as a person would once they read it (``close_callback``; off to see
  whether the page closes itself).

The page is given a script (``probe``, with ``tests.shared_page_helpers.PROBE_HEAD``)
that reports to ``POST /__report``. Every value here is synthetic.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler
from typing import Any
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient

from tests.browser_server import BrowserTestServer
from tests.mcp_oauth_helpers import SyntheticAuthServer
from tests.shared_page_helpers import PROBE_HEAD
from tests.test_preview_renderers import BROWSER, start_browser, stop_browser

CLOSE_WINDOW = "<script>setTimeout(() => window.close(), 300);</script>"


class SignInPage:
    """One person's page (``url``), served from their own signed-in client."""

    def __init__(
        self,
        client: TestClient,
        url: str,
        probe: str,
        auth: SyntheticAuthServer,
        *,
        deny_first: bool = False,
        close_callback: bool = True,
    ) -> None:
        self.reported = threading.Event()
        self.report: dict[str, Any] = {}
        self.posts: list[str] = []
        self.requested: list[str] = []  # every address the browser asked this server for
        self.authorization_urls: list[str] = []
        self.url = url
        served = self
        lock = threading.Lock()
        script = PROBE_HEAD + "<script>\n" + probe + "\n</script>\n"
        denials = [deny_first]

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *args: Any) -> None:
                return None

            def _send(self, status: int, body: bytes, kind: str, **headers: str) -> None:
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:  # noqa: N802
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                path = self.path.split("?")[0]
                served.requested.append(self.path)
                if path == "/__report":
                    served.report = json.loads(body)
                    served.reported.set()
                    self._send(204, b"", "text/plain")
                    return
                headers = {
                    k: v
                    for k, v in self.headers.items()
                    if k.lower() in ("content-type", "accept", "x-csrf-token")
                }
                served.posts.append(path)
                with lock:
                    answer = client.post(self.path, content=body, headers=headers)
                content = answer.content
                kind = answer.headers.get("content-type", "application/json")
                if path.startswith("/mcp/servers/") and path.endswith("/sign-in"):
                    content = self._stand_in(content)
                self._send(answer.status_code, content, kind)

            def _stand_in(self, content: bytes) -> bytes:
                try:
                    data = json.loads(content)
                except ValueError:
                    return content
                if isinstance(data, dict) and isinstance(data.get("authorization_url"), str):
                    served.authorization_urls.append(data["authorization_url"])
                    n = len(served.authorization_urls) - 1
                    host = self.headers.get("Host", "")
                    data["authorization_url"] = f"http://{host}/__authorise?n={n}"
                return json.dumps(data).encode("utf-8")

            def do_GET(self) -> None:  # noqa: N802
                path = self.path.split("?")[0]
                served.requested.append(self.path)
                if path == "/__authorise":
                    n = int(parse_qs(urlsplit(self.path).query)["n"][0])
                    deny = denials.pop() if denials else False
                    back = auth.authorise(served.authorization_urls[n], deny=deny)
                    parts = urlsplit(back)
                    self._send(302, b"", "text/plain", Location=f"{parts.path}?{parts.query}")
                    return
                if path == "/stream/conversation":
                    self._send(404, b"{}", "application/json")
                    return
                with lock:
                    answer = client.get(self.path, follow_redirects=False)
                kind = answer.headers.get("content-type", "application/octet-stream")
                body = answer.content
                if kind.startswith("text/html"):
                    text = body.decode("utf-8")
                    if path == served.url:
                        text = text.replace("</body>", script + "</body>", 1)
                    elif path == "/mcp/oauth/callback" and close_callback:
                        text = text.replace("</body>", CLOSE_WINDOW + "</body>", 1)
                    body = text.encode("utf-8")
                self._send(answer.status_code, body, kind)

        self.server = BrowserTestServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = int(self.server.server_address[1])
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def run_page(page: SignInPage, budget_s: float, *, popups: bool = True) -> dict[str, Any]:
    """Open ``page`` in a headless Chromium of its own and return its report.

    ``popups`` lets the page open the sign-in window from a scripted click (a person's
    click is a gesture the blocker lets through; a script's is not)."""
    assert BROWSER is not None
    profile = tempfile.TemporaryDirectory(prefix="spark-mcp-sign-in-", ignore_cleanup_errors=True)
    browser: subprocess.Popen[bytes] | None = None
    try:
        args = ["--window-size=1280,900"]
        if popups:
            args.append("--disable-popup-blocking")
        browser = start_browser(
            args, f"http://127.0.0.1:{page.port}{page.url}", profile=profile.name
        )
        assert page.reported.wait(budget_s), f"the page did not report in {budget_s} s"
        return page.report
    finally:
        if browser is not None:
            stop_browser(browser)
        page.close()
        profile.cleanup()
