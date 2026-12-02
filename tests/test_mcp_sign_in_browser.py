"""Per-user MCP sign-in on the real pages, in a real browser (server mode, PostgreSQL).

The application is the real one with warden and the per-user MCP manager of
``tests.test_mcp_per_user_web`` (``docs``: OAuth, each user signs in; ``search``:
shared), and the synthetic authorisation server (``tests.mcp_oauth_helpers``) behind a
local stand-in (``tests.mcp_sign_in_pages``). Each page is opened in a headless
Chromium; a script added to it works the controls and reports what the page shows.

* The administrator's list: each server's status in words, how many people are signed
  in to a per-user server and who (names), and Revoke with a confirmation that removes
  only that person's sign-in. The administrator's shared Sign in is not offered for a
  per-user server.
* The Edit MCP Server dialog: the sign-in mode, labelled and explained, shown only for
  OAuth, and sent with the server's settings.
* The person's tools panel: each granted server's status, Sign in for a per-user server
  they are not signed in to (the sign-in window, then the panel updates when it closes),
  Sign out with a confirmation; a blocked window is explained and starts nothing.
* The conversation: a tool that answers sign-in required shows one card naming the
  server; signing in from it offers to try the step again, which sends that as the
  person's message; a sign-in that does not complete says so and offers Sign in again; a
  shared server reconnecting or failed is said in plain words.
* No token, code or state reaches the page, and one person never sees another's state.

Without a Chromium the tests are skipped, as the other browser tests are.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from conduit import ModelRequest, ToolResultBlock
from conduit.providers.stub import StubToolCall, StubTurn
from fastapi.testclient import TestClient

from spark.identity.permissions import ADMINISTRATOR, USER
from tests.mcp_oauth_helpers import SyntheticAuthServer
from tests.mcp_sign_in_pages import SignInPage, run_page
from tests.test_conversation_sharing_web import MODEL, Script, install_runtime
from tests.test_mcp_per_user_web import (  # noqa: F401 - fixtures
    _person,
    _signed_in,
    _state,
    _tokens,
    auth,
    config,
    site,
)
from tests.test_preview_renderers import BROWSER
from tests.test_user_scoping_web import server_db  # noqa: F401 - fixture

RUN_BUDGET_S = 180

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(BROWSER is None, reason="no Chromium is installed"),
    pytest.mark.timeout(2 * RUN_BUDGET_S + 120),
]

LONG_DASHES = ("—", "–")


def _secrets(auth: SyntheticAuthServer, page: SignInPage) -> list[str]:
    """Every token, code and state the sign-ins of ``page`` used."""
    values = list(auth.issued) + list(auth.codes)
    for url in page.authorization_urls:
        query = parse_qs(urlsplit(url).query)
        values.extend(query.get("state", []))
        values.extend(query.get("code_challenge", []))
    for requested in page.requested:
        query = parse_qs(urlsplit(requested).query)
        values.extend(query.get("code", []))
        values.extend(query.get("state", []))
    return [v for v in values if v]


def _assert_nothing_secret(
    out: dict[str, Any], auth: SyntheticAuthServer, page: SignInPage
) -> None:
    html = str(out.get("html", ""))
    assert html, "the page reported no markup"
    location = str(out.get("location", ""))
    for value in _secrets(auth, page):
        assert value not in html, "a token, code or state reached the page"
        assert value not in location, "a token, code or state reached the page's address"


def _assert_plain_text(texts: list[str]) -> None:
    for text in texts:
        assert not any(dash in text for dash in LONG_DASHES), text


def _conversation(person: TestClient) -> int:
    made = person.post("/conversations/api/create", json={"name": "MCP plan", "model_id": MODEL})
    assert made.status_code == 200, made.text
    cid = int(made.json()["id"])
    saved = person.post(
        f"/chat/{cid}/api/settings", json={"memory_enabled": False, "rag_enabled": False}
    )
    assert saved.status_code == 200, saved.text
    return cid


@pytest.fixture
def chat_site(site: TestClient) -> TestClient:
    """The site with a stub model, so a conversation can be made and its page opened."""
    install_runtime(site.app, Script(), (USER, ADMINISTRATOR))
    return site


# -- The administrator's list and dialog ------------------------------------------------

ADMIN_PROBE = r"""
(async () => {
  const p = window.__probe;
  const out = {};
  try {
    const row = name => [...document.querySelectorAll('#mcp-server-list > div')]
      .find(r => (r.querySelector('strong') || {}).textContent === name);
    const box = await p.wait(() => {
      const b = document.querySelector('.mcp-people[data-server="docs"]');
      return b && b.querySelector('.mcp-people-count') ? b : null;
    }, 60000);
    out.found = !!box;
    const status = name => row(name) && row(name).querySelector('.mcp-admin-status');
    out.docsStatus = status('docs') ? status('docs').textContent : null;
    out.searchStatus = status('search') ? status('search').textContent : null;
    out.searchMessage = status('search') ? status('search').title : null;
    out.docsSharedSignIn = !!row('docs').querySelector('[onclick^="signInMCPServer"]');
    out.count = box.querySelector('.mcp-people-count').textContent;
    const toggle = box.querySelector('.mcp-people-toggle');
    out.toggleLabel = toggle.getAttribute('aria-label');
    out.expandedBefore = toggle.getAttribute('aria-expanded');
    out.listHiddenBefore = box.querySelector('.mcp-people-list').hidden;
    toggle.click();
    out.expandedAfter = toggle.getAttribute('aria-expanded');
    out.listHiddenAfter = box.querySelector('.mcp-people-list').hidden;
    out.names = [...box.querySelectorAll('.mcp-person-name')].map(n => n.textContent);
    out.revokeLabels = [...box.querySelectorAll('.mcp-person-revoke')].map(b => b.getAttribute('aria-label'));
    const asked = [];
    window.confirm = m => { asked.push(m); return false; };
    box.querySelector('.mcp-person-revoke').click();
    await p.sleep(800);
    out.countAfterCancel = box.querySelector('.mcp-people-count').textContent;
    window.confirm = m => { asked.push(m); return true; };
    out.revoked = out.names[0];
    box.querySelector('.mcp-person-revoke').click();
    out.countAfterRevoke = await p.wait(() => {
      const c = box.querySelector('.mcp-people-count');
      return c && c.textContent.startsWith('1 ') ? c.textContent : null;
    }, 30000);
    out.namesAfter = [...box.querySelectorAll('.mcp-person-name')].map(n => n.textContent);
    out.asked = asked;

    await editMCPServer('docs');
    const mode = await p.wait(() => document.getElementById('mcp-oauth-sign-in-mode'), 10000);
    await p.wait(() => document.getElementById('mcpServerModal').classList.contains('show'), 10000);
    await p.sleep(400);
    out.mode = mode.value;
    out.modeVisible = mode.getBoundingClientRect().height > 0;
    out.modeLabel = (document.querySelector('label[for="mcp-oauth-sign-in-mode"]') || {}).textContent;
    const help = document.getElementById(mode.getAttribute('aria-describedby') || '');
    out.modeHelp = help ? help.textContent.replace(/\s+/g, ' ').trim() : null;
    out.modeOptions = [...mode.options].map(o => [o.value, o.textContent]);
    out.collected = _collectMCPConfig().sign_in_mode;
    mode.value = 'shared';
    out.collectedShared = _collectMCPConfig().sign_in_mode;
    document.getElementById('mcp-auth-type').value = 'bearer';
    updateMCPAuthFields();
    out.modeVisibleForBearer = mode.getBoundingClientRect().height > 0;
    out.collectedBearer = _collectMCPConfig().sign_in_mode === undefined;
    out.texts = [...document.querySelectorAll('#section-mcp-servers, #mcpServerModal')]
      .map(e => e.textContent.replace(/\s+/g, ' '));
    out.html = document.documentElement.outerHTML;
    out.location = String(window.location.href);
  } catch (err) {
    out.errors = [String(err && err.stack || err)];
  }
  await p.report(out);
})();
"""


def test_the_administrator_sees_status_people_and_revokes_one(
    site: TestClient, auth: SyntheticAuthServer
) -> None:
    _ada, ada_guid = _signed_in(site, auth, "ada@example.com")
    _bob, bob_guid = _signed_in(site, auth, "bob@example.com")
    root, _ = _person(site, "root@example.com", ADMINISTRATOR)
    page = SignInPage(root, "/admin/tools", ADMIN_PROBE, auth)
    out = run_page(page, RUN_BUDGET_S)
    assert not out.get("errors"), out.get("errors")
    assert out["found"]
    assert out["docsStatus"] == "Each user signs in"
    assert out["searchStatus"] == "Connected" and out["searchMessage"] == "Connected."
    assert out["docsSharedSignIn"] is False
    assert out["count"] == "2 people signed in"
    assert out["toggleLabel"] == "Show who is signed in to docs"
    assert (out["expandedBefore"], out["listHiddenBefore"]) == ("false", True)
    assert (out["expandedAfter"], out["listHiddenAfter"]) == ("true", False)
    assert len(out["names"]) == 2 and all(out["names"])
    assert all(guid not in " ".join(out["names"]) for guid in (ada_guid, bob_guid))
    assert out["revokeLabels"] == [f"Revoke {n}'s sign-in to docs" for n in out["names"]]
    # Cancelled: nothing changed. Confirmed: only that person's sign-in is gone.
    assert out["countAfterCancel"] == "2 people signed in"
    assert out["countAfterRevoke"] == "1 person signed in"
    assert out["revoked"] not in out["namesAfter"] and len(out["namesAfter"]) == 1
    assert len(out["asked"]) == 2 and "Revoke" in out["asked"][0] and "docs" in out["asked"][0]
    remaining = [g for g in (ada_guid, bob_guid) if _tokens(site, g) is not None]
    assert len(remaining) == 1
    # The dialog: the mode, labelled and explained, only for OAuth, sent on save.
    assert out["mode"] == "per_user" and out["modeVisible"]
    assert out["modeLabel"] == "Sign-in mode"
    assert out["modeHelp"] and "Each user signs in" in out["modeHelp"]
    assert [v for v, _ in out["modeOptions"]] == ["shared", "per_user"]
    assert (out["collected"], out["collectedShared"]) == ("per_user", "shared")
    assert out["modeVisibleForBearer"] is False and out["collectedBearer"]
    _assert_plain_text(out["texts"] + out["names"] + out["asked"])
    _assert_nothing_secret(out, auth, page)


# -- The person's tools panel -----------------------------------------------------------

PANEL_HEAD = r"""
  const p = window.__probe;
  const out = {};
  const row = name => document.querySelector(`#tools-list [data-mcp-server="${name}"]`);
  const badge = name => row(name) && row(name).querySelector('.mcp-status');
  const note = name => row(name) && row(name).querySelector('.mcp-sign-in-note');
  const openTools = async () => {
    showSettingsModal();
    const link = await p.wait(() => document.querySelector('[data-tab="tab-tools"]'), 30000);
    link.click();
    return p.wait(() => badge('docs'), 60000);
  };
"""

PANEL_PROBE = (
    r"""
(async () => {
"""
    + PANEL_HEAD
    + r"""
  try {
    out.opened = !!(await openTools());
    out.docsBefore = badge('docs').textContent;
    out.docsLabel = badge('docs').getAttribute('aria-label');
    out.searchBefore = badge('search') ? badge('search').textContent : null;
    out.searchControls = row('search').querySelectorAll('.mcp-sign-in, .mcp-sign-out').length;
    const signIn = row('docs').querySelector('.mcp-sign-in');
    out.signInLabel = signIn && signIn.getAttribute('aria-label');
    signIn.click();
    out.docsAfter = await p.wait(() => {
      const b = badge('docs');
      return b && b.dataset.state !== 'not_signed_in' ? b.textContent : null;
    }, 60000);
    out.note = note('docs') ? note('docs').textContent : null;
    out.noteRole = note('docs') ? note('docs').getAttribute('role') : null;
    const signOut = await p.wait(() => row('docs').querySelector('.mcp-sign-out'), 10000);
    out.signOutLabel = signOut && signOut.getAttribute('aria-label');
    out.html = document.documentElement.outerHTML;
    out.location = String(window.location.href);
    const asked = [];
    window.confirm = m => { asked.push(m); return true; };
    signOut.click();
    out.docsSignedOut = await p.wait(() => {
      const b = badge('docs');
      return b && b.dataset.state === 'not_signed_in' ? b.textContent : null;
    }, 30000);
    out.asked = asked;
    out.texts = [document.getElementById('tools-list').textContent.replace(/\s+/g, ' ')];
  } catch (err) {
    out.errors = [String(err && err.stack || err)];
  }
  await p.report(out);
})();
"""
)


def test_a_person_signs_in_and_out_from_the_tools_panel(
    chat_site: TestClient, auth: SyntheticAuthServer
) -> None:
    ada, ada_guid = _person(chat_site, "ada@example.com", USER)
    _bob, bob_guid = _signed_in(chat_site, auth, "bob@example.com")
    cid = _conversation(ada)
    page = SignInPage(ada, f"/chat/{cid}", PANEL_PROBE, auth)
    out = run_page(page, RUN_BUDGET_S)
    assert not out.get("errors"), out.get("errors")
    assert out["opened"]
    # Bob is signed in; Ada's page shows only Ada's own state.
    assert out["docsBefore"] == "Not signed in"
    assert out["docsLabel"] == "docs: Not signed in"
    assert out["searchBefore"] == "Connected" and out["searchControls"] == 0
    assert out["signInLabel"] == "Sign in to docs"
    assert out["docsAfter"] in ("Signed in", "Connected")
    assert out["note"] == "Signed in to docs." and out["noteRole"] == "status"
    assert out["signOutLabel"] == "Sign out of docs"
    assert "/mcp/servers/docs/sign-in" in page.posts
    assert len(page.authorization_urls) == 1
    _assert_nothing_secret(out, auth, page)
    assert out["docsSignedOut"] == "Not signed in"
    assert len(out["asked"]) == 1 and "Sign out of docs" in out["asked"][0]
    assert _tokens(chat_site, ada_guid) is None
    assert _tokens(chat_site, bob_guid) is not None
    _assert_plain_text(out["texts"] + out["asked"])


BLOCKED_PROBE = (
    r"""
(async () => {
"""
    + PANEL_HEAD
    + r"""
  try {
    out.opened = !!(await openTools());
    // A pop-up blocker: the browser gives no window.
    window.open = () => null;
    row('docs').querySelector('.mcp-sign-in').click();
    const shown = await p.wait(() => note('docs') && !note('docs').hidden && note('docs'), 30000);
    out.note = shown ? shown.textContent : null;
    out.noteRole = shown ? shown.getAttribute('role') : null;
    await p.sleep(500);
    out.docsAfter = badge('docs').textContent;
    out.signInAgain = !!row('docs').querySelector('.mcp-sign-in:not([disabled])');
  } catch (err) {
    out.errors = [String(err && err.stack || err)];
  }
  await p.report(out);
})();
"""
)


def test_a_blocked_sign_in_window_is_explained_and_starts_nothing(
    chat_site: TestClient, auth: SyntheticAuthServer
) -> None:
    ada, ada_guid = _person(chat_site, "ada@example.com", USER)
    cid = _conversation(ada)
    page = SignInPage(ada, f"/chat/{cid}", BLOCKED_PROBE, auth)
    out = run_page(page, RUN_BUDGET_S)
    assert not out.get("errors"), out.get("errors")
    assert out["note"] == (
        "Your browser blocked the sign-in window. Allow pop-ups for this site, "
        "then choose Sign in again."
    )
    assert out["noteRole"] == "alert"
    assert out["docsAfter"] == "Not signed in" and out["signInAgain"]
    assert "/mcp/servers/docs/sign-in" not in page.posts
    assert page.authorization_urls == []
    assert _tokens(chat_site, ada_guid) is None


# -- The conversation's sign-in card ------------------------------------------------------

CARD_PROBE = r"""
(async () => {
  const p = window.__probe;
  const out = {};
  try {
    await p.wait(() => typeof updateStreamingToolComplete === 'function' && window.SparkMCPSignIn, 30000);
    const sent = [];
    window.sparkSendReply = m => sent.push(m);
    const needs = { server: 'docs', status: 'not_signed_in' };
    const event = { signInRequired: needs, mcpStatus: needs };
    appendStreamingToolStart('docs__find', {}, 't1');
    updateStreamingToolComplete('t1', 'docs__find', 'needs sign-in', 'error', null, event);
    appendStreamingToolStart('docs__find', {}, 't2');
    updateStreamingToolComplete('t2', 'docs__find', 'needs sign-in', 'error', null, event);
    const cards = document.querySelectorAll('#chat-messages .mcp-sign-in-card');
    out.cards = cards.length;
    const card = cards[0];
    out.label = card.getAttribute('aria-label');
    out.role = card.getAttribute('role');
    out.server = card.querySelector('.mcp-sign-in-server').textContent;
    out.text = card.querySelector('.mcp-sign-in-text').textContent;
    const button = card.querySelector('.mcp-card-sign-in');
    out.buttonLabel = button.getAttribute('aria-label');
    // The first sign-in is refused at the authorisation server: the card says so.
    button.click();
    out.refused = await p.wait(() => {
      const m = card.querySelector('.mcp-sign-in-message');
      return m && m.textContent ? m.textContent : null;
    }, 60000);
    out.refusedRole = card.querySelector('.mcp-sign-in-message').getAttribute('role');
    out.againEnabled = !card.querySelector('.mcp-card-sign-in').disabled;
    card.querySelector('.mcp-card-sign-in').click();
    const retry = await p.wait(() => card.querySelector('.mcp-card-retry'), 60000);
    out.signedInText = card.querySelector('.mcp-sign-in-text').textContent;
    out.retryLabel = retry && retry.getAttribute('aria-label');
    retry.click();
    out.sent = sent;
    out.retryDisabled = retry.disabled;
    // Expired: its own words. A shared server reconnecting or failed: a status line.
    const expired = { server: 'docs', status: 'sign_in_expired' };
    updateStreamingToolComplete('t3', 'docs__find', '', 'error', null, { signInRequired: expired, mcpStatus: expired });
    const last = [...document.querySelectorAll('#chat-messages .mcp-sign-in-card')].pop();
    out.expiredText = last.querySelector('.mcp-sign-in-text').textContent;
    updateStreamingToolComplete('t4', 'search__q', '', 'error', null, { mcpStatus: { server: 'search', status: 'reconnecting' } });
    updateStreamingToolComplete('t5', 'search__q', '', 'error', null, { mcpStatus: { server: 'search', status: 'failed' } });
    updateStreamingToolComplete('t6', 'search__q', 'ok', 'success', null, null);
    out.notices = [...document.querySelectorAll('#chat-messages .mcp-status-notice')]
      .map(n => [n.dataset.state, n.getAttribute('role'), n.textContent]);
    out.texts = [...document.querySelectorAll('#chat-messages .mcp-sign-in-wrapper')]
      .map(e => e.textContent.replace(/\s+/g, ' '));
    out.html = document.documentElement.outerHTML;
    out.location = String(window.location.href);
  } catch (err) {
    out.errors = [String(err && err.stack || err)];
  }
  await p.report(out);
})();
"""


def test_a_sign_in_card_signs_in_and_offers_to_try_again(
    chat_site: TestClient, auth: SyntheticAuthServer
) -> None:
    ada, ada_guid = _person(chat_site, "ada@example.com", USER)
    cid = _conversation(ada)
    page = SignInPage(ada, f"/chat/{cid}", CARD_PROBE, auth, deny_first=True)
    out = run_page(page, RUN_BUDGET_S)
    assert not out.get("errors"), out.get("errors")
    assert out["cards"] == 1, "one card per server until the person signs in"
    assert (out["role"], out["label"]) == ("group", "Sign in to docs")
    assert out["server"] == "docs"
    assert out["text"] == "docs needs you to sign in before Spark can use its tools for you."
    assert out["buttonLabel"] == "Sign in to docs"
    assert out["refused"] == "The sign-in to docs did not complete. Choose Sign in to try again."
    assert out["refusedRole"] == "alert" and out["againEnabled"]
    assert out["signedInText"] == "Signed in to docs. Spark can try the step again now."
    assert out["retryLabel"] == "Try the step again with docs"
    assert out["sent"] == ["I have signed in to docs. Please try that step again."]
    assert out["retryDisabled"]
    assert out["expiredText"].startswith("Your sign-in to docs has expired.")
    assert [(state, role) for state, role, _ in out["notices"]] == [
        ("reconnecting", "status"),
        ("failed", "status"),
    ]
    assert "search is reconnecting" in out["notices"][0][2]
    assert "search could not be reached" in out["notices"][1][2]
    assert len(page.authorization_urls) == 2
    assert _tokens(chat_site, ada_guid) is not None
    assert _state(ada)["status"]["state"] in ("connected", "signed_in")
    _assert_plain_text(out["texts"])
    _assert_nothing_secret(out, auth, page)


def test_the_page_script_logs_nothing_and_builds_no_address_with_a_secret() -> None:
    """The sign-in script never logs, and never puts the authorisation address in the
    page or its own address: it goes only to the sign-in window."""
    from pathlib import Path

    source = (
        Path(__file__).parents[1] / "src" / "spark" / "web" / "static" / "js" / "mcp_sign_in.js"
    ).read_text(encoding="utf-8")
    assert "console." not in source
    uses = [line.strip() for line in source.splitlines() if "authorization_url" in line]
    assert uses and all(
        "win.location.replace(body.authorization_url)" in u or "typeof body.authorization_url" in u
        for u in uses
    ), uses
    for forbidden in ("history.", "window.location =", "localStorage", "sessionStorage"):
        assert forbidden not in source, forbidden
    assert not any(dash in source for dash in LONG_DASHES)


# -- The card through a real turn ---------------------------------------------------------


class FindScript(Script):
    """The stub model: each prompt calls docs' ``find`` once, then answers."""

    def __init__(self) -> None:
        super().__init__()
        self.results: list[str] = []

    def __call__(self, request: ModelRequest, index: int) -> StubTurn:
        last = request.messages[-1]
        answered = [b for b in last.content if isinstance(b, ToolResultBlock)]
        if answered:
            self.results.append(str(answered[0].content))
            return StubTurn(text="Done with docs.")
        return StubTurn(tool_calls=(StubToolCall(name="find", input={"q": "plan"}),))


TURN_PROBE = r"""
(async () => {
  const p = window.__probe;
  const out = {};
  try {
    const input = await p.wait(() => document.getElementById('chat-input'), 30000);
    // The history is drawn first, so drawing it does not clear the turn's card.
    await p.wait(() => document.querySelector('#chat-messages .chat-empty-state'), 30000);
    input.value = 'Find the plan in docs';
    document.getElementById('chat-form').dispatchEvent(new Event('submit'));
    const card = await p.wait(() => document.querySelector('#chat-messages .mcp-sign-in-card'), 90000);
    out.card = !!card;
    out.server = card && card.querySelector('.mcp-sign-in-server').textContent;
    out.text = card && card.querySelector('.mcp-sign-in-text').textContent;
    await p.wait(() => !isRequestInProgress(), 60000);
    card.querySelector('.mcp-card-sign-in').click();
    const retry = await p.wait(() => card.querySelector('.mcp-card-retry'), 60000);
    retry.click();
    out.answers = await p.wait(() => {
      const found = [...document.querySelectorAll('#chat-messages .chat-message.assistant')]
        .filter(m => m.textContent.includes('Done with docs.'));
      return found.length >= 2 && !isRequestInProgress() ? found.length : null;
    }, 90000);
    out.users = [...document.querySelectorAll('#chat-messages .chat-message.user')]
      .map(m => m.textContent.replace(/\s+/g, ' ').trim());
    out.cards = document.querySelectorAll('#chat-messages .mcp-sign-in-card').length;
    out.html = document.documentElement.outerHTML;
    out.location = String(window.location.href);
  } catch (err) {
    out.errors = [String(err && err.stack || err)];
  }
  await p.report(out);
})();
"""


def test_a_turn_that_needs_a_sign_in_shows_the_card_and_tries_again(
    site: TestClient, auth: SyntheticAuthServer
) -> None:
    from spark.core.conversation_manager import ConversationManager
    from spark.database import tool_permissions

    app: Any = site.app
    script = FindScript()
    install_runtime(app, script, (USER, ADMINISTRATOR))
    app.state.conversation_manager = ConversationManager(
        app.state.sync_db,
        app.state.connections,
        user_guid="process-guid",
        mcp_manager=app.state.mcp_manager,
        mcp_loop=app.state._mcp_loop,
    )
    _signed_in(site, auth, "bob@example.com")  # the shared tool list is read through Bob's
    ada, ada_guid = _person(site, "ada@example.com", USER)
    app.state.sync_db.call(tool_permissions.set_global_tool_permission, ada_guid, "find", "allowed")
    cid = _conversation(ada)
    page = SignInPage(ada, f"/chat/{cid}", TURN_PROBE, auth)
    out = run_page(page, RUN_BUDGET_S)
    assert not out.get("errors"), out.get("errors")
    assert out["card"] and out["server"] == "docs"
    assert out["text"] == "docs needs you to sign in before Spark can use its tools for you."
    assert out["answers"] == 2
    assert any("I have signed in to docs. Please try that step again." in u for u in out["users"])
    assert out["cards"] == 1
    # The first call was refused for want of a sign-in; the retried one ran as Ada.
    assert len(script.results) == 2
    assert "sign in" in script.results[0] and "ok" in script.results[1]
    assert _tokens(site, ada_guid) is not None
    _assert_nothing_secret(out, auth, page)
