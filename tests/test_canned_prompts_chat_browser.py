"""Choosing a canned prompt from the conversation view in a real browser (SC15).

A headless Chromium opens the real chat page, as the application serves it (personal mode,
SQLite), with one user folder and prompt of its own beside the shipped System examples. A
small script drives the "Canned prompts" drop-down under the prompt box the way a user
does and records what it finds. The list is the real ``GET /api/canned-prompts`` answer;
the shared, empty and failed answers are stand-ins for it (a server's Shared section needs
another user, which personal mode has not).

* Listing: three groups (System, Mine and, on a server, Shared by owner), folders as nested
  groups, a title filter, and an empty state with a link to the management page.
* Choosing a prompt fills the prompt box and never sends: Return sends, as usual. When the
  box already holds text the drop-down asks whether to replace it or add to it (the rule,
  recorded in the session summary); the text is never lost without that choice. The box
  grows to fit, the caret ends at the end of the text and focus returns to the box.
* Keyboard: Enter or Space opens, the arrows move, Escape closes and returns focus; the
  controls carry labels a screen reader reads.
* Mutation checks (run by hand, recorded in the session summary): sending on choosing, and
  replacing the box's text without asking, must each fail a test here.

Without a Chromium the tests are skipped, as the other browser tests are.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests import test_chat_page_browser as page
from tests.test_chat_page_browser import chat_client  # noqa: F401  (fixture)
from tests.test_preview_renderers import BROWSER

pytestmark = [
    pytest.mark.skipif(BROWSER is None, reason="no Chromium is installed"),
    pytest.mark.timeout(2 * page.RUN_BUDGET_S + 60),
]

API = "/api/canned-prompts"
WEEKLY = "Summarise the week.\nList the decisions made.\nList the open questions."
DRAFT = "My draft"

PROBE = r"""
<script>
(function () {
  const out = { errors: [], steps: {} };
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
  const frame = () => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
  const $ = id => document.getElementById(id);
  const shown = el => !!el && el.getClientRects().length > 0;
  const box = el => {
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return { left: r.left, top: r.top, right: r.right, bottom: r.bottom,
             width: r.width, height: r.height };
  };
  const key = (el, k, extra) => el.dispatchEvent(new KeyboardEvent('keydown',
    Object.assign({ key: k, bubbles: true, cancelable: true }, extra || {})));
  const sent = [];
  function listing() {
    const menu = $('canned-menu');
    return [...menu.querySelectorAll('[data-canned-group]')].filter(shown).map(g => ({
      group: g.dataset.cannedGroup,
      heading: (g.querySelector('.canned-group-name') || {}).textContent,
      owners: [...g.querySelectorAll('.canned-owner-name')].map(o => o.textContent.trim()),
      folders: [...g.querySelectorAll('[data-canned-folder]')].filter(shown).map(f => ({
        name: f.querySelector('.canned-folder-name').textContent.trim(),
        depth: f.parentElement.closest('[data-canned-folder]')
          ? f.parentElement.closest('[data-canned-folder]')
              .querySelector('.canned-folder-name').textContent.trim() : null })),
      items: [...g.querySelectorAll('[data-canned-prompt]')].filter(shown).map(b => ({
        title: b.textContent.trim(),
        folder: b.closest('[data-canned-folder]')
          ? b.closest('[data-canned-folder]').querySelector('.canned-folder-name')
              .textContent.trim() : null })),
    }));
  }
  const titles = () => [...$('canned-menu').querySelectorAll('[data-canned-prompt]')]
    .filter(shown).map(b => b.textContent.trim());
  const itemFor = title => [...$('canned-menu').querySelectorAll('[data-canned-prompt]')]
    .find(b => b.textContent.trim() === title);
  const open = async () => {
    if (!shown($('canned-menu'))) $('canned-toggle').click();
    await wait(() => shown($('canned-menu')) && !shown($('canned-loading')), 20000);
    await frame();
  };
  const state = () => {
    const input = $('chat-input');
    return { value: input.value, sent: sent.slice(), menuOpen: shown($('canned-menu')),
      expanded: $('canned-toggle').getAttribute('aria-expanded'),
      focusInInput: document.activeElement === input,
      focusId: document.activeElement && (document.activeElement.id
        || document.activeElement.dataset.cannedPrompt || document.activeElement.dataset.cannedAction || ''),
      caret: [input.selectionStart, input.selectionEnd], height: input.getBoundingClientRect().height,
      ask: shown($('canned-ask')) };
  };
  const typed = text => { const i = $('chat-input'); i.value = text; i.dispatchEvent(new Event('input', { bubbles: true })); };
  const close = async () => { if (shown($('canned-menu'))) key($('canned-menu'), 'Escape'); await frame(); };
  const realFetch = window.fetch.bind(window);
  const stub = (status, body) => { window.fetch = (url, opts) => String(url).includes('/api/canned-prompts')
    ? Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }))
    : realFetch(url, opts); };
  const prompt = (id, title, extra) => Object.assign({ id, title, instructions: 'Do ' + title + '.',
    folder_id: null, section: 'mine', role: 'owner', can_edit: true, can_manage: true }, extra || {});
  const folder = (id, name, extra) => Object.assign({ id, name, parent_id: null, folders: [], prompts: [] }, extra || {});

  async function run() {
    try {
      out.history = !!(await wait(() =>
        document.getElementById('chat-messages').textContent.includes('Here is your chart.'), 90000));
      await wait(() => document.querySelector('.chart-card .chart-card-canvas[data-drawn]'), 90000);
      await wait(() => false, 1000);
      window.sendMessageWithSSE = (cid, message) => { sent.push(message); };
      const input = $('chat-input');
      const toggle = $('canned-toggle');
      out.present = !!toggle && !!$('canned-menu');
      if (!out.present) return;
      out.start = state();
      out.labels = { toggle: toggle.getAttribute('aria-label') || toggle.textContent.trim(),
        text: toggle.textContent.trim(), haspopup: toggle.getAttribute('aria-haspopup'),
        controls: toggle.getAttribute('aria-controls'), expandedClosed: toggle.getAttribute('aria-expanded'),
        menu: $('canned-menu').getAttribute('aria-label') || '',
        filter: $('canned-filter').getAttribute('aria-label') || '',
        list: $('canned-list').getAttribute('aria-label') || '',
        tag: toggle.tagName, type: toggle.type };
      const note = $('chat-disclaimer');
      out.place = { toggle: box(toggle), form: box($('chat-form')), note: box(note),
        noteShown: shown(note), after: toggle.closest('#canned-picker').previousElementSibling.id,
        before: toggle.closest('#canned-picker').nextElementSibling.id };

      // 1. Listing from the real API
      await open();
      out.opened = state();
      out.menuBox = box($('canned-menu'));
      out.window = { w: window.innerWidth, h: window.innerHeight };
      out.listing = listing();
      out.manage = ($('canned-menu').querySelector('a.canned-manage') || {}).textContent || null;
      out.emptyShown = shown($('canned-empty'));

      // 2. Filtering by title
      const filter = $('canned-filter');
      filter.value = 'WEEKLY';
      filter.dispatchEvent(new Event('input', { bubbles: true }));
      await frame();
      out.filtered = titles();
      out.filteredGroups = listing().map(g => g.group);
      filter.value = 'zzz-nothing';
      filter.dispatchEvent(new Event('input', { bubbles: true }));
      await frame();
      out.filteredNone = { titles: titles(), message: ($('canned-nomatch') && shown($('canned-nomatch'))) };
      filter.value = '';
      filter.dispatchEvent(new Event('input', { bubbles: true }));
      await frame();
      out.unfiltered = titles().length;

      // 3. Choosing into an empty box: fills, never sends, Return then sends
      const startHeight = input.getBoundingClientRect().height;
      itemFor('Weekly summary').click();
      await frame();
      out.chosen = state();
      out.chosen.startHeight = startHeight;
      out.chosen.scrollsToEnd = input.scrollTop + input.clientHeight >= input.scrollHeight - 2;
      key(input, 'Enter');
      await frame();
      out.returned = state();

      // 4. Choosing when the box has text: asks; replace, add and cancel
      typed(%DRAFT%);
      await open();
      itemFor('Weekly summary').click();
      await frame();
      out.asked = state();
      out.askButtons = [...$('canned-ask').querySelectorAll('[data-canned-action]')]
        .map(b => b.dataset.cannedAction);
      out.askText = $('canned-ask').textContent.replace(/\s+/g, ' ').trim();
      $('canned-ask').querySelector('[data-canned-action="cancel"]').click();
      await frame();
      out.cancelled = state();
      itemFor('Weekly summary').click();
      await frame();
      $('canned-ask').querySelector('[data-canned-action="add"]').click();
      await frame();
      out.added = state();
      await open();
      itemFor('Weekly summary').click();
      await frame();
      $('canned-ask').querySelector('[data-canned-action="replace"]').click();
      await frame();
      out.replaced = state();
      out.sentAfterAll = sent.slice();

      // 5. A box of only white space counts as empty
      typed('  \n ');
      await open();
      itemFor('Weekly summary').click();
      await frame();
      out.blank = state();
      typed('');

      // 6. Keyboard
      toggle.focus();
      key(toggle, 'Enter');
      await open();
      out.kbEnter = state();
      out.kbFocusAfterOpen = document.activeElement.id;
      key(document.activeElement, 'ArrowDown');
      await frame();
      out.kbFirst = state();
      key(document.activeElement, 'ArrowDown');
      await frame();
      out.kbSecond = state();
      key(document.activeElement, 'ArrowUp');
      await frame();
      out.kbBack = state();
      key(document.activeElement, 'Escape');
      await frame();
      out.kbEscape = state();
      key(toggle, ' ');
      await open();
      out.kbSpace = state();
      key(document.activeElement, 'ArrowDown');
      await frame();
      const focused = document.activeElement;
      out.kbFocusedTitle = focused.textContent.trim();
      key(focused, 'Enter');
      await frame();
      out.kbChosen = state();
      out.kbChosenTitle = focused.textContent.trim();
      typed('');
      await close();

      // 7. Shared (a server), grouped by owner
      stub(200, { server: true, sharing: true, can_manage_system: false,
        system: { folders: [], prompts: [prompt(1, 'House style', { section: 'system', role: 'reader' })] },
        mine: { folders: [folder(2, 'Reports', { folders: [folder(3, 'Weekly', { parent_id: 2,
          prompts: [prompt(4, 'Friday wrap', { folder_id: 3 })] })] })], prompts: [prompt(5, '<b>Bold</b> & co')] },
        shared: { owners: [{ owner_guid: 'g1', owner: 'Rita', prompts: [prompt(6, 'Team style', { section: 'shared', role: 'reader' })] },
                           { owner_guid: 'g2', owner: 'Sam', prompts: [prompt(7, 'Audit notes', { section: 'shared', role: 'modifier' })] }] } });
      await open();
      out.server = { listing: listing(), bold: !!$('canned-menu').querySelector('b') };
      await close();

      // 8. Personal mode without a Shared section, and nothing at all
      stub(200, { server: false, sharing: false, can_manage_system: true,
        system: { folders: [], prompts: [] }, mine: { folders: [], prompts: [] }, shared: null });
      await open();
      out.empty = { listing: listing(), empty: shown($('canned-empty')),
        text: $('canned-empty').textContent.replace(/\s+/g, ' ').trim(),
        link: ($('canned-empty').querySelector('a') || {}).getAttribute
          ? $('canned-empty').querySelector('a').getAttribute('href') : null,
        titles: titles() };
      await close();

      // 9. A failed load
      stub(500, { error: 'boom' });
      await open();
      out.failed = { shown: shown($('canned-error')), text: ($('canned-error') || {}).textContent || '',
        role: ($('canned-error') || { getAttribute: () => null }).getAttribute('role') };
      await close();
    } catch (err) {
      out.errors.push(String(err && err.stack || err));
    }
    await fetch('/__report', { method: 'POST', body: JSON.stringify(out) });
  }
  window.addEventListener('load', () => setTimeout(run, 0));
})();
</script>
""".replace("%DRAFT%", repr(DRAFT))


@pytest.fixture(scope="module")
def report(chat_client: tuple[TestClient, int]) -> dict[str, Any]:  # noqa: F811
    client, _ = chat_client
    folder = client.post(f"{API}/folders", json={"name": "Reports"}).json()["id"]
    made = client.post(
        API,
        json={"title": "Weekly summary", "instructions": WEEKLY, "folder_id": folder},
    )
    assert made.status_code == 200, made.text
    loose = client.post(API, json={"title": "Plain note", "instructions": "A plain note."})
    assert loose.status_code == 200, loose.text
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(page, "PROBE", PROBE)
        found = page.open_page(*chat_client, "light", "desktop", "1400,1000")
    assert found["errors"] == []
    assert found["history"] is True
    assert found["present"] is True, "the chat page has no canned prompts drop-down"
    return found


# --- The drop-down and its list ------------------------------------------------------


def test_the_drop_down_sits_under_the_prompt_box_and_hides_nothing(
    report: dict[str, Any],
) -> None:
    place = report["place"]
    assert report["labels"]["text"] == "Canned prompts"
    assert place["after"] == "chat-form"
    assert place["before"] == "chat-disclaimer"
    assert place["noteShown"] is True
    assert place["toggle"]["top"] >= place["form"]["bottom"] - 0.5
    assert place["toggle"]["bottom"] <= place["note"]["top"] + 0.5
    assert report["start"]["menuOpen"] is False


def test_it_lists_the_three_groups_with_folders_as_nested_groups(
    report: dict[str, Any],
) -> None:
    groups = {g["group"]: g for g in report["listing"]}
    assert list(groups) == ["system", "mine"], "personal mode has no Shared group"
    assert groups["system"]["heading"] == "System"
    assert groups["mine"]["heading"] == "Mine"
    assert {f["name"] for f in groups["system"]["folders"]} == {"Examples"}
    assert len(groups["system"]["items"]) == 3
    assert all(i["folder"] == "Examples" for i in groups["system"]["items"])
    assert groups["mine"]["folders"] == [{"name": "Reports", "depth": None}]
    assert {(i["title"], i["folder"]) for i in groups["mine"]["items"]} == {
        ("Weekly summary", "Reports"),
        ("Plain note", None),
    }
    assert report["emptyShown"] is False
    assert report["manage"] and "anage" in report["manage"]
    assert report["opened"]["expanded"] == "true"
    menu, win = report["menuBox"], report["window"]
    assert menu["top"] >= 0 and menu["bottom"] <= win["h"] and menu["right"] <= win["w"]


def test_a_server_lists_shared_by_owner_and_nested_folders(
    report: dict[str, Any],
) -> None:
    groups = {g["group"]: g for g in report["server"]["listing"]}
    assert list(groups) == ["system", "mine", "shared"]
    assert groups["shared"]["heading"] == "Shared"
    assert groups["shared"]["owners"] == ["From Rita", "From Sam"]
    assert [i["title"] for i in groups["shared"]["items"]] == [
        "Team style",
        "Audit notes",
    ]
    assert groups["mine"]["folders"] == [
        {"name": "Reports", "depth": None},
        {"name": "Weekly", "depth": "Reports"},
    ]
    assert ("Friday wrap", "Weekly") in {(i["title"], i["folder"]) for i in groups["mine"]["items"]}
    assert report["server"]["bold"] is False, "a title was treated as markup"
    assert "<b>Bold</b> & co" in [i["title"] for i in groups["mine"]["items"]]


def test_the_filter_narrows_by_title_and_keeps_only_groups_with_a_match(
    report: dict[str, Any],
) -> None:
    assert report["filtered"] == ["Weekly summary"]
    assert report["filteredGroups"] == ["mine"]
    assert report["filteredNone"]["titles"] == []
    assert report["filteredNone"]["message"] is True
    assert report["unfiltered"] == 5


def test_an_empty_list_says_so_and_links_to_the_management_page(
    report: dict[str, Any],
) -> None:
    empty = report["empty"]
    assert empty["empty"] is True
    assert empty["titles"] == []
    assert empty["link"] == "/canned-prompts"
    assert "no canned prompts" in empty["text"].lower()


def test_a_failed_load_is_announced(report: dict[str, Any]) -> None:
    failed = report["failed"]
    assert failed["shown"] is True
    assert failed["role"] == "alert"
    assert "could not" in failed["text"].lower()


# --- Choosing -------------------------------------------------------------------------


def test_choosing_fills_the_box_without_sending(report: dict[str, Any]) -> None:
    chosen = report["chosen"]
    assert chosen["value"] == WEEKLY
    assert chosen["sent"] == [], "choosing a prompt sent it"
    assert chosen["menuOpen"] is False
    assert chosen["expanded"] == "false"
    assert chosen["ask"] is False


def test_the_box_grows_the_caret_ends_at_the_text_and_focus_returns(
    report: dict[str, Any],
) -> None:
    chosen = report["chosen"]
    assert chosen["height"] > chosen["startHeight"] + 20, "the box did not grow to fit"
    assert chosen["caret"] == [len(WEEKLY), len(WEEKLY)]
    assert chosen["focusInInput"] is True


def test_return_then_sends_as_usual(report: dict[str, Any]) -> None:
    assert report["returned"]["sent"] == [WEEKLY]
    assert report["returned"]["value"] == ""


def test_text_in_the_box_is_never_lost_without_asking(report: dict[str, Any]) -> None:
    asked = report["asked"]
    assert asked["ask"] is True, "no question was asked"
    assert asked["value"] == DRAFT, "the text was changed before the user chose"
    assert asked["sent"] == [WEEKLY], "asking sent something"
    assert report["askButtons"] == ["replace", "add", "cancel"]
    assert "replace" in report["askText"].lower() and "add" in report["askText"].lower()
    cancelled = report["cancelled"]
    assert cancelled["value"] == DRAFT
    assert cancelled["sent"] == [WEEKLY]


def test_add_keeps_the_text_and_replace_swaps_it(report: dict[str, Any]) -> None:
    added = report["added"]
    assert added["value"] == DRAFT + "\n\n" + WEEKLY
    assert added["caret"] == [len(added["value"])] * 2
    assert added["focusInInput"] is True and added["menuOpen"] is False and added["ask"] is False
    replaced = report["replaced"]
    assert replaced["value"] == WEEKLY
    assert replaced["caret"] == [len(WEEKLY)] * 2
    assert replaced["focusInInput"] is True and replaced["menuOpen"] is False
    assert report["sentAfterAll"] == [WEEKLY], "choosing, adding or replacing sent a message"


def test_a_box_of_white_space_counts_as_empty(report: dict[str, Any]) -> None:
    blank = report["blank"]
    assert blank["ask"] is False
    assert blank["value"] == WEEKLY


# --- Keyboard and labels --------------------------------------------------------------


def test_enter_and_space_open_it_and_focus_moves_into_it(
    report: dict[str, Any],
) -> None:
    assert report["kbEnter"]["menuOpen"] is True
    assert report["kbEnter"]["expanded"] == "true"
    assert report["kbFocusAfterOpen"] == "canned-filter"
    assert report["kbSpace"]["menuOpen"] is True
    assert report["kbSpace"]["expanded"] == "true"


def test_arrows_move_and_escape_closes_and_returns_focus(
    report: dict[str, Any],
) -> None:
    assert report["kbFirst"]["focusId"] not in ("", "canned-filter")
    assert report["kbSecond"]["focusId"] != report["kbFirst"]["focusId"]
    assert report["kbBack"]["focusId"] == report["kbFirst"]["focusId"]
    escaped = report["kbEscape"]
    assert escaped["menuOpen"] is False
    assert escaped["expanded"] == "false"
    assert escaped["focusId"] == "canned-toggle"
    assert escaped["value"] == "", "Escape changed the prompt box"


def test_enter_on_a_focused_prompt_chooses_it_without_sending(
    report: dict[str, Any],
) -> None:
    chosen = report["kbChosen"]
    assert chosen["value"], "Enter on a prompt did not fill the box"
    assert chosen["value"] != WEEKLY
    assert chosen["menuOpen"] is False
    assert chosen["focusInInput"] is True
    assert chosen["sent"] == [WEEKLY]


def test_the_controls_carry_labels_a_screen_reader_reads(
    report: dict[str, Any],
) -> None:
    labels = report["labels"]
    assert labels["tag"] == "BUTTON" and labels["type"] == "button"
    assert labels["toggle"] == "Canned prompts"
    assert labels["haspopup"] in ("true", "menu", "dialog", "listbox")
    assert labels["controls"] == "canned-menu"
    assert labels["expandedClosed"] == "false"
    assert labels["menu"] and labels["filter"] and labels["list"]
