"""Wave 44 live findings on the real pages, in a real browser (server mode, PostgreSQL).

* Question 128, end to end: a shared MCP server whose connection is lost with a call, in
  a real turn through the stub model, shows the chat's status line ("search is
  reconnecting"), and the model is told in plain words.
* Question 131: after a per-user sign-in, the pop-up's last page says the sign-in is the
  person's own and that they can return to Spark, and closes itself after a short pause;
  the shared administrator wording stays for a shared sign-in, which does not close
  itself; a per-user page that is not a pop-up stays open. No token, code or state is in
  the page.

The application is the real one with warden and the MCP manager of
``tests.test_mcp_per_user_web``, and the synthetic authorisation server
(``tests.mcp_oauth_helpers``) behind a local stand-in (``tests.mcp_sign_in_pages``).
Without a Chromium the tests are skipped, as the other browser tests are.
"""

from __future__ import annotations

import tempfile
import threading
from http.server import BaseHTTPRequestHandler
from typing import Any

import pytest
from conduit import ModelRequest, ToolResultBlock
from conduit.providers.stub import StubToolCall, StubTurn
from fastapi.testclient import TestClient

from spark.identity.permissions import ADMINISTRATOR, USER
from spark.mcp_integration.servers import to_config
from tests.browser_server import BrowserTestServer
from tests.mcp_oauth_helpers import SyntheticAuthServer
from tests.mcp_sign_in_pages import SignInPage, run_page
from tests.shared_page_helpers import PROBE_HEAD
from tests.test_conversation_sharing_web import Script, install_runtime
from tests.test_mcp_per_user_web import (  # noqa: F401 - fixtures
    SERVERS,
    _person,
    _signed_in,
    _tokens,
    auth,
    config,
    site,
)
from tests.test_mcp_sign_in_browser import (
    LONG_DASHES,
    PANEL_HEAD,
    _assert_nothing_secret,
    _conversation,
)
from tests.test_preview_renderers import BROWSER, start_browser, stop_browser
from tests.test_sign_in_standard import render
from tests.test_user_scoping_web import server_db  # noqa: F401 - fixture

RUN_BUDGET_S = 180

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(BROWSER is None, reason="no Chromium is installed"),
    pytest.mark.timeout(2 * RUN_BUDGET_S + 120),
]


# -- Question 128: a shared server lost in a real turn -------------------------------------


class DroppingClient:
    """A shared server's client that lists ``look`` and loses its connection with a call."""

    def __init__(self, config: Any) -> None:
        self.config = config
        self.name = config.name
        self.connected = False
        self.calls = 0

    async def connect(self) -> bool:
        self.connected = True
        return True

    async def disconnect(self) -> None:
        self.connected = False

    async def list_tools(self) -> list[dict[str, Any]]:
        return [
            {"name": "look", "description": "Look it up", "inputSchema": {}, "server": self.name}
        ]

    async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self.calls += 1
        self.connected = False
        raise RuntimeError(f"MCP server '{self.name}' could not complete the call (closed)")


class LookScript(Script):
    """The stub model: each prompt calls search's ``look`` once, then answers."""

    def __init__(self) -> None:
        super().__init__()
        self.results: list[str] = []

    def __call__(self, request: ModelRequest, index: int) -> StubTurn:
        last = request.messages[-1]
        answered = [b for b in last.content if isinstance(b, ToolResultBlock)]
        if answered:
            self.results.append(str(answered[0].content))
            return StubTurn(text="Search is reconnecting; try again shortly.")
        return StubTurn(tool_calls=(StubToolCall(name="look", input={"q": "plan"}),))


STATUS_PROBE = r"""
(async () => {
  const p = window.__probe;
  const out = {};
  try {
    const input = await p.wait(() => document.getElementById('chat-input'), 30000);
    await p.wait(() => document.querySelector('#chat-messages .chat-empty-state'), 30000);
    input.value = 'Look up the plan';
    document.getElementById('chat-form').dispatchEvent(new Event('submit'));
    const line = await p.wait(() => document.querySelector('#chat-messages .mcp-status-notice'), 90000);
    out.state = line && line.dataset.state;
    out.role = line && line.getAttribute('role');
    out.text = line && line.textContent;
    await p.wait(() => !isRequestInProgress(), 60000);
    out.lines = document.querySelectorAll('#chat-messages .mcp-status-notice').length;
    out.cards = document.querySelectorAll('#chat-messages .mcp-sign-in-card').length;
    out.html = document.documentElement.outerHTML;
    out.location = String(window.location.href);
  } catch (err) {
    out.errors = [String(err && err.stack || err)];
  }
  await p.report(out);
})();
"""


def test_a_shared_server_lost_in_a_real_turn_shows_the_status_line(
    site: TestClient, auth: SyntheticAuthServer
) -> None:
    from spark.core.conversation_manager import ConversationManager
    from spark.database import tool_permissions

    app: Any = site.app
    manager = app.state.mcp_manager
    manager._client_factory = DroppingClient  # search becomes a server that drops calls
    search = next(e for e in SERVERS if e["name"] == "search")
    site.portal.call(manager.connect_server, to_config(search, None))  # type: ignore[attr-defined]
    script = LookScript()
    install_runtime(app, script, (USER, ADMINISTRATOR))
    app.state.conversation_manager = ConversationManager(
        app.state.sync_db,
        app.state.connections,
        user_guid="process-guid",
        mcp_manager=manager,
        mcp_loop=app.state._mcp_loop,
    )
    ada, ada_guid = _person(site, "ada@example.com", USER)
    app.state.sync_db.call(tool_permissions.set_global_tool_permission, ada_guid, "look", "allowed")
    cid = _conversation(ada)
    page = SignInPage(ada, f"/chat/{cid}", STATUS_PROBE, auth)
    out = run_page(page, RUN_BUDGET_S)
    assert not out.get("errors"), out.get("errors")
    assert (out["state"], out["role"]) == ("reconnecting", "status")
    assert out["text"].startswith("search is reconnecting")
    assert out["lines"] == 1 and out["cards"] == 0
    # The model was told in plain words, and the call reached the server once.
    assert len(script.results) == 1
    assert "search" in script.results[0] and "is not connected" in script.results[0]
    assert "reconnecting" in script.results[0]
    assert manager.servers["search"].calls == 1
    assert manager.server_status("search")["state"] in ("reconnecting", "connected")


# -- Question 131: the sign-in window's last page ----------------------------------------

POPUP_PROBE = (
    r"""
(async () => {
"""
    + PANEL_HEAD
    + r"""
  try {
    let popup = null;
    const open = window.open.bind(window);
    window.open = (...args) => { popup = open(...args); return popup; };
    out.opened = !!(await openTools());
    row('docs').querySelector('.mcp-sign-in').click();
    const read = () => {
      try {
        const r = popup && popup.document.querySelector('.mcp-sign-in-result');
        return r ? popup.document.body.innerText : null;
      } catch (err) { return null; }
    };
    out.popupText = await p.wait(read, 60000);
    try { out.popupHtml = popup.document.documentElement.outerHTML; } catch (err) { out.popupHtml = ''; }
    const shown = Date.now();
    out.closedItself = !!(await p.wait(() => popup.closed, 15000));
    out.openFor = Date.now() - shown;
    out.docsAfter = await p.wait(() => {
      const b = badge('docs');
      return b && b.dataset.state !== 'not_signed_in' ? b.textContent : null;
    }, 60000);
    out.html = document.documentElement.outerHTML;
    out.location = String(window.location.href);
  } catch (err) {
    out.errors = [String(err && err.stack || err)];
  }
  await p.report(out);
})();
"""
)


def test_a_per_user_sign_in_page_speaks_to_the_person_and_closes_itself(
    site: TestClient, auth: SyntheticAuthServer
) -> None:
    install_runtime(site.app, Script(), (USER, ADMINISTRATOR))
    ada, ada_guid = _person(site, "ada@example.com", USER)
    cid = _conversation(ada)
    page = SignInPage(ada, f"/chat/{cid}", POPUP_PROBE, auth, close_callback=False)
    out = run_page(page, RUN_BUDGET_S)
    assert not out.get("errors"), out.get("errors")
    text = " ".join(out["popupText"].split())
    assert "You are signed in to the MCP server docs as yourself." in text
    assert "Its tools are now available to you in Spark." in text
    assert "You can close this window and return to Spark." in text
    assert "roles it is granted to" not in text and "settings page" not in text
    assert not any(dash in text for dash in LONG_DASHES)
    assert out["closedItself"], "the pop-up did not close itself"
    assert 500 <= out["openFor"] <= 12000, out["openFor"]
    assert out["docsAfter"] in ("Signed in", "Connected")
    assert _tokens(site, ada_guid) is not None
    _assert_nothing_secret({"html": out["popupHtml"], "location": ""}, auth, page)
    _assert_nothing_secret(out, auth, page)


# The result page on its own, served by a thin server: opened as a pop-up, or reached by
# navigating (as a tab the person opened would be).

STANDALONE_PROBE = r"""
(async () => {
  const p = window.__probe;
  const out = {};
  try {
    const read = win => {
      try {
        const r = win && win.document.querySelector('.mcp-sign-in-result');
        return r ? win.document.body.innerText : null;
      } catch (err) { return null; }
    };
    const popup = window.open('/result/per-user', 'spark-mcp-sign-in', 'popup=yes,width=520,height=720');
    out.perUserText = await p.wait(() => read(popup), 30000);
    out.perUserClosed = !!(await p.wait(() => popup.closed, 15000));
    const shared = window.open('/result/shared', 'spark-mcp-shared', 'popup=yes,width=520,height=720');
    out.sharedText = await p.wait(() => read(shared), 30000);
    await p.sleep(4000);
    out.sharedClosed = shared.closed;
    shared.close();
    const failed = window.open('/result/per-user-failed', 'spark-mcp-failed', 'popup=yes,width=520,height=720');
    out.failedText = await p.wait(() => read(failed), 30000);
    await p.sleep(4000);
    out.failedClosed = failed.closed;
    failed.close();
    // Not a pop-up: this window itself goes to the page, after a page of its own.
    await p.report(out);
  } catch (err) {
    out.errors = [String(err && err.stack || err)];
    await p.report(out);
  }
})();
"""

TAB_PROBE = r"""
(async () => {
  const p = window.__probe;
  const out = {};
  try {
    out.text = document.body.innerText;
    out.history = history.length;
    await p.sleep(4000);
    out.stillOpen = !window.closed;
  } catch (err) {
    out.errors = [String(err && err.stack || err)];
  }
  await p.report(out);
})();
"""


class ResultPages:
    """A thin server for the result page alone: rendered with each outcome."""

    def __init__(self, probe: str, *, tab_probe: bool = False) -> None:
        self.reported = threading.Event()
        self.report: dict[str, Any] = {}
        pages = {
            "/result/per-user": {"signed_in": True, "server": "docs", "per_user": True},
            "/result/shared": {
                "signed_in": True,
                "server": "search",
                "per_user": False,
            },
            "/result/per-user-failed": {
                "signed_in": False,
                "server": "docs",
                "per_user": True,
                "message": "The sign-in was refused.",
            },
        }
        served = self
        head = PROBE_HEAD + "<script>\n" + probe + "\n</script>\n"

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *args: Any) -> None:
                return None

            def _send(self, body: str) -> None:
                data = body.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self) -> None:
                import json

                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                served.report = json.loads(body)
                served.reported.set()
                self.send_response(204)
                self.end_headers()

            def do_GET(self) -> None:
                path = self.path.split("?")[0]
                if path == "/start":
                    self._send(f"<!DOCTYPE html><html><body>start{head}</body></html>")
                    return
                if path == "/start-tab":
                    self._send(
                        "<!DOCTYPE html><html><body>start<script>"
                        "setTimeout(() => { location.href = '/result/per-user?tab=1'; }, 300);"
                        "</script></body></html>"
                    )
                    return
                html = render("mcp_sign_in.html", **pages[path])
                if tab_probe and "tab=1" in self.path:
                    html = html.replace("</body>", head + "</body>", 1)
                self._send(html)

        self.server = BrowserTestServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = int(self.server.server_address[1])
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def run(self, path: str) -> dict[str, Any]:
        profile = tempfile.TemporaryDirectory(
            prefix="spark-mcp-result-", ignore_cleanup_errors=True
        )
        browser = None
        try:
            browser = start_browser(
                ["--window-size=1280,900", "--disable-popup-blocking"],
                f"http://127.0.0.1:{self.port}{path}",
                profile=profile.name,
            )
            assert self.reported.wait(RUN_BUDGET_S), "the page did not report"
            return self.report
        finally:
            if browser is not None:
                stop_browser(browser)
            self.server.shutdown()
            self.server.server_close()
            profile.cleanup()


def test_only_a_per_user_pop_up_closes_itself() -> None:
    out = ResultPages(STANDALONE_PROBE).run("/start")
    assert not out.get("errors"), out.get("errors")
    assert "as yourself" in out["perUserText"] and out["perUserClosed"]
    shared = " ".join(out["sharedText"].split())
    assert "Signed in to the MCP server search. Its tools are available to the roles" in shared
    assert "return to the settings page" in shared
    assert out["sharedClosed"] is False, "a shared sign-in's page closed itself"
    failed = " ".join(out["failedText"].split())
    assert "Your sign-in to the MCP server docs did not succeed." in failed
    assert "The sign-in was refused." in failed
    assert "return to Spark" in failed
    assert out["failedClosed"] is False, "a failed sign-in's page closed before it was read"


def test_a_per_user_page_that_is_not_a_pop_up_stays_open() -> None:
    out = ResultPages(TAB_PROBE, tab_probe=True).run("/start-tab")
    assert not out.get("errors"), out.get("errors")
    assert "as yourself" in out["text"]
    assert out["history"] >= 2
    assert out["stillOpen"]


def test_the_callback_tells_a_per_user_sign_in_apart(
    site: TestClient, auth: SyntheticAuthServer
) -> None:
    """The real callback route: a per-user sign-in gets the person's wording."""
    from tests.test_mcp_per_user_web import _callback, _start

    ada, _ = _person(site, "ada@example.com", USER)
    url, _ = _start(ada, auth)
    resp = _callback(ada, url)
    assert resp.status_code == 200, resp.text
    assert "as yourself" in resp.text and "return to Spark" in resp.text
    assert "roles it is granted to" not in resp.text
    for value in auth.issued:
        assert value not in resp.text
