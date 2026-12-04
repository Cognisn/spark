"""The proposed canned prompt card in a real browser (SC16, SC17).

A headless Chromium opens the real chat page, as the application serves it (personal mode,
SQLite). The conversation's history holds propose_canned_prompt calls and their results,
as the conversation manager stores them; a small script then drives the cards the way a
user does, and also plays a call through the streaming path.

* A card shows the call's title, the folder SPARK matched (or the new folder it offers)
  and the instructions, all editable, with Save and Dismiss; the model's text is set as
  text, never as markup. An error result, or a result without the card line, draws none.
* Save is the ordinary create route as the user: a new folder first when the card offers
  one, then the prompt, with the user's edits. Dismiss sends nothing.
* A card drawn again from the history shows Saved when the user already has that prompt.
* An empty title is refused on the card, and nothing is sent.

Without a Chromium the tests are skipped, as the other browser tests are.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from spark.canned_prompts.suggestions import PROPOSAL_MARKER
from spark.database import messages as msgdb
from tests import test_chat_page_browser as page
from tests.test_chat_page_browser import chat_client  # noqa: F401  (fixture)
from tests.test_preview_renderers import BROWSER

pytestmark = [
    pytest.mark.skipif(BROWSER is None, reason="no Chromium is installed"),
    pytest.mark.timeout(2 * page.RUN_BUDGET_S + 60),
]

API = "/api/canned-prompts"
USER = page.USER
WEEKLY = "Summarise this week's notes.\nList the decisions made."
BOLD = "<b>Bold</b> & co"
KEPT = "<b>Already</b> kept"


def line(folder_id: int | None = None, folder: str | None = None, new: str | None = None) -> str:
    data = {"folder_id": folder_id, "folder": folder, "new_folder": new}
    return (
        f"{PROPOSAL_MARKER} {json.dumps(data, separators=(',', ':'))}\n"
        "The user sees a card proposing the canned prompt. Nothing has been saved."
    )


PROBE = r"""
<script>
(function () {
  const out = { errors: [], posts: [] };
  window.addEventListener('error', e => {
    if (!String(e.message).startsWith('ResizeObserver loop')) out.errors.push(String(e.message));
  });
  function wait(check, ms) {
    return new Promise(resolve => {
      const start = Date.now();
      (function poll() {
        let value = null;
        try { value = check(); } catch (err) { value = null; }
        if (value || Date.now() - start > ms) return resolve(value);
        setTimeout(poll, 50);
      })();
    });
  }
  const realFetch = window.fetch.bind(window);
  window.fetch = (url, opts) => {
    const method = String((opts && opts.method) || 'GET').toUpperCase();
    if (method !== 'GET') {
      out.posts.push({ url: String(url), method,
        body: opts && opts.body ? JSON.parse(opts.body) : null,
        csrf: !!(opts && opts.headers && (opts.headers['X-CSRF-Token']
          || (opts.headers.get && opts.headers.get('X-CSRF-Token')))) });
    }
    return realFetch(url, opts);
  };
  const cards = () => [...document.querySelectorAll('#chat-messages .canned-card')];
  const view = card => {
    const f = card.querySelector('form');
    const select = f && f.elements.folder;
    return {
      state: card.dataset.state,
      label: card.getAttribute('aria-label'),
      stateText: card.querySelector('.canned-card-state').textContent,
      title: f ? f.elements.title.value : null,
      instructions: f ? f.elements.instructions.value : null,
      folder: select ? select.options[select.selectedIndex].textContent : null,
      folders: select ? [...select.options].map(o => o.textContent) : null,
      newFolderShown: f ? !f.querySelector('.canned-card-new-folder').hidden : null,
      newFolder: f ? f.elements.new_folder.value : null,
      bold: !!card.querySelector('b'),
      savedTitle: (card.querySelector('.canned-card-saved-title') || {}).textContent || null,
      labelled: f ? [...f.querySelectorAll('input, select, textarea')].every(c =>
        !!f.querySelector(`label[for="${c.id}"]`)) : null,
      buttons: [...card.querySelectorAll('button')].map(b => b.textContent.trim()),
      link: (card.querySelector('a.canned-card-link') || {}).href || null,
    };
  };
  async function mine() {
    const body = await (await realFetch('/api/canned-prompts')).json();
    const found = [];
    (function walk(section, path) {
      (section.prompts || []).forEach(p => found.push({ title: p.title, folder: path,
        instructions: p.instructions }));
      (section.folders || []).forEach(f => walk(f, path ? path + '/' + f.name : f.name));
    })(body.mine, null);
    return found;
  }

  async function run() {
    try {
      out.drawn = !!(await wait(() => cards().length >= 3
        && cards().every(c => c.dataset.state !== 'pending' || c.querySelector('form')), 90000));
      out.history = cards().map(view);

      // 1. Edit the first card (a new folder) and save it
      const first = cards()[0];
      first.querySelector('form').elements.title.value = 'Weekly summary (edited)';
      out.posts.length = 0;
      first.querySelector('button[data-action="save"]').click();
      await wait(() => first.dataset.state === 'saved', 20000);
      out.saved = { view: view(first), posts: out.posts.slice(), mine: await mine() };

      // 2. Dismiss the second (existing folder, markup in its title): nothing is sent
      const second = cards()[1];
      out.posts.length = 0;
      second.querySelector('button[data-action="dismiss"]').click();
      await wait(() => second.dataset.state === 'dismissed', 5000);
      out.dismissed = { view: view(second), posts: out.posts.slice(), mine: await mine() };

      // 3. The streaming path: the call's params, then its result
      appendStreamingToolStart('propose_canned_prompt',
        { title: 'Streamed', instructions: 'Do the streamed thing.', requested_by_user: true }, 'st1');
      updateStreamingToolComplete('st1', 'propose_canned_prompt', %LINE%, 'success', null, null);
      appendStreamingToolStart('propose_canned_prompt', { title: 'Refused', instructions: 'x' }, 'st2');
      updateStreamingToolComplete('st2', 'propose_canned_prompt', 'Nothing was proposed: limits', 'error', null, null);
      await wait(() => cards().length === 4 && cards()[3].querySelector('form'), 20000);
      const streamed = cards()[3];
      out.streamed = view(streamed);
      out.cardCount = cards().length;
      const form = streamed.querySelector('form');
      form.elements.title.value = '   ';
      out.posts.length = 0;
      streamed.querySelector('button[data-action="save"]').click();
      await wait(() => false, 300);
      out.emptyTitle = { message: streamed.querySelector('.canned-card-message').textContent,
        role: streamed.querySelector('.canned-card-message').getAttribute('role'),
        posts: out.posts.slice(), state: streamed.dataset.state };
      form.elements.title.value = 'Streamed';
      form.elements.folder.value = '';
      form.elements.folder.dispatchEvent(new Event('change'));
      streamed.querySelector('button[data-action="save"]').click();
      await wait(() => streamed.dataset.state === 'saved', 20000);
      out.streamedSaved = { posts: out.posts.slice(), mine: await mine() };
    } catch (err) {
      out.errors.push('probe: ' + (err && err.stack || err));
    }
    await realFetch('/__report', { method: 'POST', body: JSON.stringify(out) });
  }
  window.addEventListener('load', () => setTimeout(run, 0));
})();
</script>
""".replace("%LINE%", json.dumps(line()))


@pytest.fixture(scope="module")
def report(chat_client: tuple[TestClient, int]) -> dict[str, Any]:  # noqa: F811
    client, cid = chat_client
    reports = client.post(f"{API}/folders", json={"name": "Reports"}).json()["id"]
    done = client.post(API, json={"title": KEPT, "instructions": "Keep it."})
    assert done.status_code == 200, done.text
    db: Any = client.app.state.sync_db  # type: ignore[attr-defined]
    calls = [
        ("p1", {"title": "Weekly summary", "instructions": WEEKLY, "folder": "Weekly"}),
        (
            "p2",
            {
                "title": BOLD,
                "instructions": "Mind the <i>markup</i>.",
                "folder": "Reports",
            },
        ),
        ("p3", {"title": KEPT, "instructions": "Keep it."}),
        ("p4", {"title": "Too long", "instructions": "x"}),
        ("p5", {"title": "No line", "instructions": "x"}),
    ]
    blocks = [{"type": "text", "text": "Here are some canned prompts to keep."}]
    blocks += [
        {"type": "tool_use", "id": uid, "name": "propose_canned_prompt", "input": args}
        for uid, args in calls
    ]
    results = [
        {"type": "tool_result", "tool_use_id": "p1", "content": line(new="Weekly")},
        {
            "type": "tool_result",
            "tool_use_id": "p2",
            "content": line(reports, "Reports"),
        },
        {"type": "tool_result", "tool_use_id": "p3", "content": line()},
        {
            "type": "tool_result",
            "tool_use_id": "p4",
            "content": "Nothing was proposed: too long",
            "is_error": True,
        },
        {"type": "tool_result", "tool_use_id": "p5", "content": "no card here"},
    ]
    db.call(msgdb.add_message, cid, "user", "Save these as canned prompts.", 5, USER)
    db.call(msgdb.add_message, cid, "assistant", json.dumps(blocks), 5, USER)
    db.call(msgdb.add_message, cid, "user", "[TOOL_RESULTS]" + json.dumps(results), 5, USER)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(page, "PROBE", PROBE)
        patch.setattr(page.ServedChat, "forward_posts", True)
        found = page.open_page(client, cid, "dark", "desktop", "1280,900")
    assert found["errors"] == []
    assert found["drawn"] is True
    return found


def test_history_draws_a_card_for_each_proposal_with_a_card_line(
    report: dict[str, Any],
) -> None:
    history = report["history"]
    assert len(history) == 3, "an error result or a result without the line draws no card"
    assert all(card["label"] == "Proposed canned prompt" for card in history)


def test_a_card_shows_the_draft_editable_with_save_and_dismiss(
    report: dict[str, Any],
) -> None:
    first = report["history"][0]
    assert first["state"] == "pending"
    assert first["title"] == "Weekly summary"
    assert first["instructions"] == WEEKLY
    assert first["folder"] == "New folder: Weekly"
    assert first["newFolderShown"] is True and first["newFolder"] == "Weekly"
    assert first["buttons"] == ["Save", "Dismiss"]
    assert first["labelled"] is True
    assert "Nothing is saved unless you press Save" in first["stateText"]
    second = report["history"][1]
    assert second["folder"] == "Reports" and second["newFolderShown"] is False
    assert second["folders"][0] == "No folder (top level)" and "Reports" in second["folders"]


def test_the_models_text_is_never_markup(report: dict[str, Any]) -> None:
    second = report["history"][1]
    assert second["title"] == BOLD
    assert second["instructions"] == "Mind the <i>markup</i>."
    assert second["bold"] is False


def test_a_prompt_already_kept_shows_saved(report: dict[str, Any]) -> None:
    third = report["history"][2]
    assert third["state"] == "saved"
    assert third["bold"] is False, "a saved card's title was treated as markup"
    assert third["savedTitle"] == KEPT
    assert third["buttons"] == []
    assert third["link"] and third["link"].endswith("/canned-prompts")


def test_save_creates_the_folder_then_the_prompt_as_the_user(
    report: dict[str, Any],
) -> None:
    saved = report["saved"]
    assert saved["view"]["state"] == "saved"
    assert "Saved to My Canned Prompts" in saved["view"]["stateText"]
    posts = saved["posts"]
    assert [p["url"] for p in posts] == [f"{API}/folders", API]
    assert posts[0]["body"] == {"name": "Weekly"}
    assert posts[1]["body"]["title"] == "Weekly summary (edited)"
    assert posts[1]["body"]["instructions"] == WEEKLY
    assert isinstance(posts[1]["body"]["folder_id"], int)
    assert {
        "title": "Weekly summary (edited)",
        "folder": "Weekly",
        "instructions": WEEKLY,
    } in (saved["mine"])


def test_dismiss_sends_nothing(report: dict[str, Any]) -> None:
    dismissed = report["dismissed"]
    assert dismissed["posts"] == []
    assert dismissed["view"]["state"] == "dismissed"
    assert "Nothing was saved" in dismissed["view"]["stateText"]
    assert BOLD not in {p["title"] for p in dismissed["mine"]}


def test_the_streaming_path_draws_the_card_from_the_calls_params(
    report: dict[str, Any],
) -> None:
    assert report["cardCount"] == 4, "an error result draws no card"
    streamed = report["streamed"]
    assert streamed["title"] == "Streamed"
    assert streamed["instructions"] == "Do the streamed thing."
    assert streamed["folder"] == "No folder (top level)"


def test_an_empty_title_is_refused_on_the_card(report: dict[str, Any]) -> None:
    empty = report["emptyTitle"]
    assert empty["posts"] == []
    assert empty["state"] == "pending"
    assert empty["message"] == "Give the prompt a title."
    assert empty["role"] == "alert"
    saved = report["streamedSaved"]
    assert [p["url"] for p in saved["posts"]] == [API]
    assert saved["posts"][0]["body"]["folder_id"] is None
    assert {
        "title": "Streamed",
        "folder": None,
        "instructions": "Do the streamed thing.",
    } in (saved["mine"])
