"""A held prompt counts as seen only while a page of the sender's can be seen.

A turn's held prompt (a tool permission or an agent model approval) waits
:data:`~spark.web.interactions.AWAY_LIMIT` seconds while no page of the sender's has
the conversation open, and :data:`~spark.web.interactions.SEEN_LIMIT` seconds from the
moment one is. A page names itself with an id of its own and says whether the user can
see it: with its message (``POST /stream/chat``), with its live view (``GET
/stream/conversation``) and on each change (``POST /stream/presence``). A hidden page
(a tab in the background, another application in front) does not count as open, so the
shorter limit starts only when a page with the prompt can be seen. A page that names
nothing, or never says whether it can be seen, counts as open, as before. Only the
sender's own pages count, in a shared conversation as in any other.

The record is tested on its own (:class:`~spark.web.interactions.TurnRecord`), the
routes end to end in both modes (SQLite and the in-process bus; PostgreSQL and the bus
over ``pg_notify``), and the page in a headless Chromium.
"""

from __future__ import annotations

import json
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from spark.core.cancellation import CancellationToken
from spark.core.conversation_manager import PERMISSION_UNANSWERED
from spark.web import interactions
from spark.web.endpoints import streaming
from spark.web.interactions import PERMISSION, TurnRecord
from tests.browser_server import BrowserTestServer
from tests.test_background_turns_web import (  # noqa: F401  (fixtures)
    VIC,
    PageEvents,
    World,
    _body,
    _warden_id,
    leave_mid_turn,
    personal_world,
    server_world,
    turn_is_over,
    wait_for,
    world,
)
from tests.test_chat_page_browser import chat_client  # noqa: F401  (a module fixture)
from tests.test_preview_renderers import BROWSER, start_browser, stop_browser
from tests.test_user_scoping_web import _signed_in, client, host, server_db  # noqa: F401

ADA = "user-ada-example"

# -- The record -------------------------------------------------------------------------------


def _app() -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(state=SimpleNamespace())


def _record() -> TurnRecord:
    record = TurnRecord(_app(), 7, ADA, "stream-1", CancellationToken(), publish=lambda e, d: None)
    record.open()
    return record


class Pages:
    """Pages of the sender's giving signs of presence every 20 ms, as a sending stream's
    polling and a live view do, each with the visibility it last reported."""

    def __init__(self, record: TurnRecord) -> None:
        self.record = record
        # page id (or "" for a page that names nothing) -> visible (None: never said)
        self.pages: dict[str, bool | None] = {}
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            for page, visible in list(self.pages.items()):
                if page:
                    self.record.present(page, visible)
                else:
                    self.record.present()
            time.sleep(0.02)

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(2)


@pytest.fixture
def short_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(interactions, "SEEN_LIMIT", 0.4)
    monkeypatch.setattr(interactions, "AWAY_LIMIT", 1.2)
    monkeypatch.setattr(interactions, "PRESENCE_FRESH", 0.3)
    monkeypatch.setattr(interactions, "WAIT_STEP", 0.02)


@pytest.fixture
def pages() -> Iterator[Pages]:
    feeder = Pages(_record())
    try:
        yield feeder
    finally:
        feeder.stop()


def _ask(record: TurnRecord) -> tuple[threading.Thread, dict[str, Any]]:
    out: dict[str, Any] = {}

    def run() -> None:
        started = time.monotonic()
        out["answer"] = record.ask(PERMISSION, "p1", {"tool_name": "web_search", "params": {}})
        out["took"] = time.monotonic() - started

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, out


class TestTheRecord:
    def test_a_hidden_page_does_not_start_the_seen_limit(
        self, short_limits: None, pages: Pages
    ) -> None:
        pages.pages["page-a"] = False
        thread, out = _ask(pages.record)
        thread.join(5)
        assert out["answer"] is None
        assert out["took"] >= 1.2 - 0.05

    def test_becoming_visible_starts_the_seen_limit(self, short_limits: None, pages: Pages) -> None:
        pages.pages["page-a"] = False
        thread, out = _ask(pages.record)
        time.sleep(0.6)  # hidden past the seen limit: still waiting
        assert thread.is_alive()
        pages.pages["page-a"] = True
        thread.join(5)
        assert out["answer"] is None
        assert 1.0 - 0.05 <= out["took"] < 1.2

    def test_a_sign_without_visibility_keeps_the_pages_last_report(
        self, short_limits: None, pages: Pages
    ) -> None:
        # The sending stream's polling names the page but not its visibility.
        pages.record.present("page-a", False)
        pages.pages["page-a"] = None
        thread, out = _ask(pages.record)
        thread.join(5)
        assert out["took"] >= 1.2 - 0.05

    def test_one_hidden_and_one_visible_page_is_seen(
        self, short_limits: None, pages: Pages
    ) -> None:
        pages.pages["page-a"] = False
        pages.pages["page-b"] = True
        thread, out = _ask(pages.record)
        thread.join(5)
        assert 0.4 - 0.05 <= out["took"] < 1.0

    def test_two_hidden_pages_are_away(self, short_limits: None, pages: Pages) -> None:
        pages.pages["page-a"] = False
        pages.pages["page-b"] = False
        thread, out = _ask(pages.record)
        thread.join(5)
        assert out["took"] >= 1.2 - 0.05

    @pytest.mark.parametrize("page", ["", "page-a"], ids=["no page id", "never said"])
    def test_a_page_that_never_reports_counts_as_open_as_before(
        self, short_limits: None, pages: Pages, page: str
    ) -> None:
        pages.pages[page] = None
        thread, out = _ask(pages.record)
        thread.join(5)
        assert 0.4 - 0.05 <= out["took"] < 1.0

    def test_a_page_that_names_nothing_counts_beside_a_hidden_one(
        self, short_limits: None, pages: Pages
    ) -> None:
        pages.pages["page-a"] = False
        pages.pages[""] = None
        thread, out = _ask(pages.record)
        thread.join(5)
        assert 0.4 - 0.05 <= out["took"] < 1.0

    def test_a_hidden_pages_lapsed_sign_counts_for_nothing(
        self, short_limits: None, pages: Pages
    ) -> None:
        # A visible page that has gone (its signs lapsed) is not open either.
        pages.record.present("page-a", True)
        time.sleep(0.4)
        thread, out = _ask(pages.record)
        thread.join(5)
        assert out["took"] >= 1.2 - 0.05

    def test_once_seen_the_limit_runs_on_when_the_page_is_hidden_again(
        self, short_limits: None, pages: Pages
    ) -> None:
        pages.pages["page-a"] = True
        thread, out = _ask(pages.record)
        time.sleep(0.15)
        pages.pages["page-a"] = False
        thread.join(5)
        assert 0.4 - 0.05 <= out["took"] < 1.0


# -- The routes, end to end -------------------------------------------------------------------

# Seconds a prompt seen waits in these tests, and the margin a timing assertion allows.
SEEN = 1.5
SLACK = 1.0


@pytest.fixture
def short_prompts(monkeypatch: pytest.MonkeyPatch) -> None:
    """A page counts as open for a moment only, a prompt seen waits briefly, and a live
    view gives a sign of presence often."""
    monkeypatch.setattr(interactions, "PRESENCE_FRESH", 0.4)
    monkeypatch.setattr(interactions, "SEEN_LIMIT", SEEN)
    monkeypatch.setattr(interactions, "AWAY_LIMIT", 60.0)
    monkeypatch.setattr(streaming, "PRESENCE_EVERY", 0.1)


@contextmanager
def sending(browser: TestClient, cid: int, **page: Any) -> Iterator[PageEvents]:
    """Send a message and keep the page's stream open, as the sending page does."""
    body = {"message": "hello", "conversation_id": cid, **page}
    with browser.stream("POST", "/stream/chat", json=body) as resp:
        assert resp.status_code == 200
        events = PageEvents(resp.iter_lines())
        try:
            yield events
        finally:
            resp.close()
            events.join()


@contextmanager
def watching(browser: TestClient, cid: int, query: str = "") -> Iterator[PageEvents]:
    """Watch the conversation as a page does, naming itself in ``query``."""
    with browser.stream("GET", f"/stream/conversation?conversation_id={cid}{query}") as resp:
        assert resp.status_code == 200, resp.read()
        events = PageEvents(resp.iter_lines())
        try:
            yield events
        finally:
            resp.close()
            events.join()


def _report(browser: TestClient, world: World, page: str, visible: bool) -> None:
    answer = browser.post("/stream/presence", json=_body(world, page=page, visible=visible))
    assert answer.status_code == 204, answer.text


def _prompt_raised(world: World) -> float:
    world.manager.ask.set()
    wait_for(lambda: getattr(world.app.state, "permission_events", {}))
    return time.monotonic()


def _ended(world: World) -> float:
    wait_for(lambda: "permission" in world.manager.answers, timeout=30)
    assert world.manager.answers["permission"] == PERMISSION_UNANSWERED
    return time.monotonic()


def _still_held(world: World) -> None:
    time.sleep(SEEN + SLACK)  # past the seen limit, and the page's presence too
    assert "permission" not in world.manager.answers
    assert getattr(world.app.state, "permission_events", {})


def _finish(world: World) -> None:
    world.manager.release.set()
    wait_for(lambda: turn_is_over(world))


class TestTheSendingPage:
    def test_hidden_it_holds_the_prompt_until_it_is_seen_again(
        self, world: World, short_prompts: None
    ) -> None:
        world.manager.prompts = ["permission"]
        with sending(world.sender, world.cid, page="page-a", visible=True):
            assert world.manager.started.wait(20)
            _report(world.sender, world, "page-a", False)
            _prompt_raised(world)
            _still_held(world)
            shown = time.monotonic()
            _report(world.sender, world, "page-a", True)
            ended = _ended(world)
            assert SEEN - 0.1 <= ended - shown < SEEN + SLACK + 1.0
            _finish(world)

    def test_visible_it_starts_the_seen_limit_at_once(
        self, world: World, short_prompts: None
    ) -> None:
        world.manager.prompts = ["permission"]
        with sending(world.sender, world.cid, page="page-a", visible=True):
            assert world.manager.started.wait(20)
            raised = _prompt_raised(world)
            assert _ended(world) - raised < SEEN + SLACK
            _finish(world)

    @pytest.mark.parametrize(
        "page",
        [{}, {"page": "<not an id>", "visible": False}],
        ids=["an old page", "a page id that is not one"],
    )
    def test_a_page_that_cannot_report_keeps_the_seen_limit(
        self, world: World, short_prompts: None, page: dict[str, Any]
    ) -> None:
        world.manager.prompts = ["permission"]
        with sending(world.sender, world.cid, **page):
            assert world.manager.started.wait(20)
            raised = _prompt_raised(world)
            assert _ended(world) - raised < SEEN + SLACK
            _finish(world)


class TestWatchingPages:
    def test_a_hidden_page_that_becomes_visible_starts_the_seen_limit(
        self, world: World, short_prompts: None
    ) -> None:
        world.manager.prompts = ["permission"]
        leave_mid_turn(world.sender, world.cid)
        assert world.manager.started.wait(20)
        time.sleep(1.0)  # the page that sent has gone, and its presence has lapsed
        with watching(world.sender, world.cid, "&page=page-b&visible=0") as events:
            _prompt_raised(world)
            _still_held(world)
            shown = time.monotonic()
            _report(world.sender, world, "page-b", True)
            ended = _ended(world)
            assert ended - shown < SEEN + SLACK + 1.0
            _finish(world)
        # The page's report is never shown to a page.
        assert streaming.VISIBILITY_EVENT not in {e for e, _ in events.seen}

    def test_one_hidden_page_and_one_visible_page(self, world: World, short_prompts: None) -> None:
        world.manager.prompts = ["permission"]
        leave_mid_turn(world.sender, world.cid)
        assert world.manager.started.wait(20)
        time.sleep(1.0)  # the page that sent has gone, and its presence has lapsed
        with watching(world.sender, world.cid, "&page=page-b&visible=0"):
            _prompt_raised(world)
            _still_held(world)
            with watching(world.sender, world.cid, "&page=page-c&visible=1"):
                shown = time.monotonic()
                assert _ended(world) - shown < SEEN + SLACK + 1.0
                _finish(world)

    def test_a_watching_page_that_names_nothing_counts_as_open(
        self, world: World, short_prompts: None
    ) -> None:
        world.manager.prompts = ["permission"]
        leave_mid_turn(world.sender, world.cid)
        assert world.manager.started.wait(20)
        time.sleep(1.0)  # the page that sent has gone, and its presence has lapsed
        with watching(world.sender, world.cid):
            raised = _prompt_raised(world)
            assert _ended(world) - raised < SEEN + SLACK + 1.0
            _finish(world)

    def test_the_sending_page_hidden_and_its_live_view_hide_together(
        self, world: World, short_prompts: None
    ) -> None:
        # The sending page's live view names the same page: hidden, neither counts.
        world.manager.prompts = ["permission"]
        with watching(world.sender, world.cid, "&page=page-a&visible=1"):
            with sending(world.sender, world.cid, page="page-a", visible=True):
                assert world.manager.started.wait(20)
                _report(world.sender, world, "page-a", False)
                _prompt_raised(world)
                _still_held(world)
                _report(world.sender, world, "page-a", True)
                _ended(world)
                _finish(world)


class TestTheReport:
    @pytest.mark.parametrize(
        "body",
        [{"page": "page-a"}, {"visible": True}, {"page": "a b", "visible": True}],
        ids=["no visibility", "no page", "not a page id"],
    )
    def test_a_report_that_says_nothing_is_refused(self, world: World, body: Any) -> None:
        answer = world.sender.post("/stream/presence", json=_body(world, **body))
        assert answer.status_code == 400

    def test_an_unknown_conversation_answers_404(self, world: World) -> None:
        answer = world.sender.post(
            "/stream/presence", json={"conversation_id": 999999, "page": "p", "visible": True}
        )
        assert answer.status_code == 404

    def test_a_report_with_no_turn_running_changes_nothing(self, world: World) -> None:
        _report(world.sender, world, "page-a", False)
        assert interactions.record_for_conversation(world.app, world.cid) is None


@pytest.mark.postgres
class TestOnlyTheSendersPages:
    def test_a_stranger_answers_404(self, server_world: World) -> None:
        world = server_world
        stranger, _ = _signed_in(world.client, "grace@example.com")
        answer = stranger.post("/stream/presence", json=_body(world, page="p", visible=True))
        assert answer.status_code == 404

    def test_another_members_visible_page_does_not_count(
        self, server_world: World, short_prompts: None
    ) -> None:
        world = server_world
        vic, _ = _signed_in(world.client, VIC)
        shared = world.sender.post(
            f"/conversations/api/{world.cid}/members",
            json={"user_id": _warden_id(world, VIC), "role": "contributor"},
        )
        assert shared.status_code == 200, shared.text
        world.manager.prompts = ["permission"]
        with sending(world.sender, world.cid, page="page-a", visible=True):
            assert world.manager.started.wait(20)
            _report(world.sender, world, "page-a", False)
            with watching(vic, world.cid, "&page=page-a&visible=1"):
                # Vic's page even borrows the sender's page id: it is still not theirs.
                _report(vic, world, "page-a", True)
                _prompt_raised(world)
                _still_held(world)
            _report(world.sender, world, "page-a", True)
            _ended(world)
            _finish(world)


# -- The page -----------------------------------------------------------------------------------

RUN_BUDGET_S = 90

PROBE = r"""
<script>
(function () {
  const out = { errors: [] };
  window.addEventListener('error', e => {
    if (!String(e.message).startsWith('ResizeObserver loop')) out.errors.push(String(e.message));
  });
  let hidden = false;
  Object.defineProperty(document, 'visibilityState', {
    configurable: true, get: () => (hidden ? 'hidden' : 'visible') });
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });
  const tick = ms => new Promise(r => setTimeout(r, ms));
  async function run() {
    try {
      out.page = window.SparkPresence && SparkPresence.id();
      hidden = true;
      document.dispatchEvent(new Event('visibilitychange'));
      await tick(300);
      hidden = false;
      document.dispatchEvent(new Event('visibilitychange'));
      await tick(300);
      // A live view that opens again while the page is hidden says so once it is ready.
      hidden = true;
      window.SparkSharing._onEvent('ready', { me: 'u1', turn: null });
      await tick(300);
      hidden = false;
      sendMessageWithSSE(conversationId, 'hello', []);
      await tick(1500);
    } catch (err) {
      out.errors.push(String(err && err.stack || err));
    }
    await fetch('/__report', { method: 'POST', body: JSON.stringify(out) });
  }
  window.addEventListener('load', () => setTimeout(run, 500));
})();
</script>
"""


class Served:
    """The real chat page with the probe injected; the page's stream requests recorded."""

    def __init__(self, client: TestClient, conversation: int) -> None:
        self.reported = threading.Event()
        self.report: dict[str, Any] = {}
        self.posts: list[tuple[str, Any]] = []
        self.watches: list[dict[str, list[str]]] = []
        lock = threading.Lock()
        served = self
        self.url = f"/chat/{conversation}"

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
                path = urlparse(self.path).path
                if path == "/__report":
                    served.report = json.loads(body)
                    served.reported.set()
                    self._send(204, b"", "text/plain")
                    return
                if path.startswith("/stream/"):
                    try:
                        served.posts.append((path, json.loads(body)))
                    except ValueError:
                        served.posts.append((path, None))
                    self._send(204 if path == "/stream/presence" else 404, b"", "text/plain")
                    return
                self._send(404, b"{}", "application/json")

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                if parsed.path.startswith("/stream/"):
                    if parsed.path == "/stream/conversation":
                        served.watches.append(parse_qs(parsed.query))
                    self._send(404, b"{}", "application/json")
                    return
                with lock:
                    answer = client.get(self.path, follow_redirects=False)
                kind = answer.headers.get("content-type", "application/octet-stream")
                body = answer.content
                if parsed.path == served.url and kind.startswith("text/html"):
                    text = body.decode("utf-8").replace("</body>", PROBE + "</body>", 1)
                    body = text.encode("utf-8")
                self._send(answer.status_code, body, kind)

        self.server = BrowserTestServer(("127.0.0.1", 0), Handler)
        self.port = int(self.server.server_address[1])
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.mark.skipif(BROWSER is None, reason="no Chromium is installed")
@pytest.mark.timeout(RUN_BUDGET_S + 60)
def test_the_page_reports_when_it_is_hidden_and_seen_again(
    chat_client: tuple[TestClient, int],  # noqa: F811
) -> None:
    client, cid = chat_client
    served = Served(client, cid)
    try:
        with tempfile.TemporaryDirectory(
            prefix="spark-presence-", ignore_cleanup_errors=True
        ) as profile:
            browser = start_browser(
                ["--window-size=1280,800"],
                f"http://127.0.0.1:{served.port}{served.url}",
                profile=profile,
            )
            try:
                finished = served.reported.wait(RUN_BUDGET_S)
            finally:
                stop_browser(browser)
        assert finished, f"the page did not report in {RUN_BUDGET_S} s"
    finally:
        served.close()
    report = served.report
    assert report["errors"] == []
    page = report["page"]
    assert page and streaming.page_id(page) == page
    # Its live view names it, as visible when it opened.
    assert served.watches and served.watches[0]["page"] == [page]
    assert served.watches[0]["visible"] == ["1"]
    # Each change is reported, and a live view ready on a hidden page says so.
    presence = [body for path, body in served.posts if path == "/stream/presence"]
    assert presence == [
        {"conversation_id": cid, "page": page, "visible": False},
        {"conversation_id": cid, "page": page, "visible": True},
        {"conversation_id": cid, "page": page, "visible": False},
    ]
    # Its message names it too, and says it can be seen.
    [sent] = [body for path, body in served.posts if path == "/stream/chat"]
    assert sent["page"] == page and sent["visible"] is True
