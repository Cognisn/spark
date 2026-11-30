"""buttons.js under Node with a small fake DOM, and the chat page's static guarantees.

* Parsing a set line: only a well-formed id and a whole-number conversation.
* Drawing: labels as text, every button a real <button>, a disabled button focusable
  with aria-disabled and its reason in the detail it describes, hover and focus showing
  the tool, target and change, Escape hiding it.
* Clicking sends the button id with an empty body; a disabled button sends nothing; a
  bulk write shows the confirmation with its count, and Confirm sends only the token;
  a toggle shows the state the server answers; a failure shows a short notice.
* Reply sets: one click chooses and hands the label to the send path; a multi-select set
  needs Send; a locked set's options are disabled with the choice highlighted; a live
  update redraws the set.
* chat.js loads and hooks buttons.js; buttons.js never writes markup and fetches only
  the buttons API.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

WEB = Path(__file__).resolve().parents[1] / "src" / "spark" / "web"
JS = WEB / "static" / "js"
BUTTONS_JS = JS / "buttons.js"
CHAT_JS = JS / "chat.js"
SHARE_JS = JS / "share.js"
CHAT_HTML = WEB / "templates" / "chat.html"

NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="Node is not installed")

SET = "SetAbCdEfGhIjKlMnOpQrStUv"
TOGGLE = "TglAbCdEfGhIjKlMnOpQrStUv"
WRITE = "WrtAbCdEfGhIjKlMnOpQrStUv"
READ = "RedAbCdEfGhIjKlMnOpQrStUv"
BULK = "BlkAbCdEfGhIjKlMnOpQrStUv"

_DOM = r"""
class ClassList {
  constructor(el) { this.el = el; }
  _all() { return this.el.className.split(/\s+/).filter(Boolean); }
  add(c) { const a = this._all(); if (!a.includes(c)) a.push(c); this.el.className = a.join(' '); }
  remove(c) { this.el.className = this._all().filter(x => x !== c).join(' '); }
  contains(c) { return this._all().includes(c); }
  toggle(c, on) { if (on === undefined) on = !this.contains(c); if (on) this.add(c); else this.remove(c); return on; }
}
class El {
  constructor(tag) {
    this.tagName = tag.toUpperCase(); this.children = []; this.attrs = {}; this.dataset = {};
    this.className = ''; this._text = ''; this.hidden = false; this.disabled = false;
    this.listeners = {}; this.parentNode = null; this.type = ''; this.classList = new ClassList(this);
  }
  set textContent(v) { this._text = String(v); this.children = []; }
  get textContent() { return this._text + this.children.map(c => c.textContent).join(''); }
  set innerHTML(v) { throw new Error('innerHTML used'); }
  set id(v) { this.attrs.id = v; } get id() { return this.attrs.id; }
  appendChild(c) { if (c.parentNode) c.remove(); c.parentNode = this; this.children.push(c); return c; }
  remove() { if (this.parentNode) { const p = this.parentNode; p.children = p.children.filter(x => x !== this); this.parentNode = null; } }
  after(node) { const p = this.parentNode; node.remove(); node.parentNode = p; p.children.splice(p.children.indexOf(this) + 1, 0, node); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  addEventListener(k, f) { (this.listeners[k] = this.listeners[k] || []).push(f); }
  fire(k, e) { (this.listeners[k] || []).forEach(f => f(e || { key: '' })); }
  focus() { globalThis.focused = this; this.fire('focus'); }
  matches(sel) {
    if (sel.startsWith('.')) return this.classList.contains(sel.slice(1));
    const m = sel.match(/^\[data-([a-z-]+)="(.*)"\]$/);
    if (m) { const key = m[1].replace(/-([a-z])/g, (_, c) => c.toUpperCase()); return this.dataset[key] === m[2]; }
    return this.tagName === sel.toUpperCase();
  }
  querySelectorAll(sel) {
    const out = [];
    const walk = (n) => n.children.forEach(c => { if (c.matches(sel)) out.push(c); walk(c); });
    walk(this); return out;
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
}
const root = new El('body');
globalThis.window = globalThis;
globalThis.CSS = { escape: (s) => s };
globalThis.document = {
  createElement: (t) => new El(t),
  querySelectorAll: (sel) => root.querySelectorAll(sel),
};
globalThis.requests = [];
globalThis.answers = [];
globalThis.fetch = async (url, init) => {
  requests.push({ url, method: (init && init.method) || 'GET', body: init && init.body ? JSON.parse(init.body) : null });
  const next = answers.length ? answers.shift() : { ok: true, status: 200, data: {} };
  return { ok: next.ok !== false, status: next.status || 200, json: async () => next.data };
};
globalThis.sent = [];
globalThis.sparkSendReply = (m) => sent.push(m);
const settle = async () => { for (let i = 0; i < 20; i++) await new Promise(r => setImmediate(r)); };
"""

_SCRIPT = r"""
const B = require(process.argv[1]);
const ids = JSON.parse(process.argv[2]);
const btn = (id, kind, cls, enabled, reason, detail) => ({
  id, kind, label: kind === 'toggle' ? 'Relevant' : '<b>Tag</b> all', class: cls, count: id === ids.bulk ? 3 : 1,
  enabled, reason: reason || '', detail: detail || { tool: 'update_document_tags', target: 'doc-1', change: 'tags: ["x"]' },
});
const view = (reply, buttons) => ({ id: ids.set, conversation_id: 7, buttons: buttons || [], reply: reply || null });
const out = {};
(async () => {
  const line = (o) => '[spark-buttons] ' + JSON.stringify(o);
  out.parse = [
    B.parse('x\n' + line({ set: ids.set, conversation_id: 7 }) + '\ny'),
    B.parse(line({ set: '<img src=x>', conversation_id: 7 })),
    B.parse(line({ set: ids.set, conversation_id: '7x' })),
    B.parse('[spark-buttons] not json'),
    B.parse('nothing'),
  ];
  out.urls = [B.setUrl(ids.set), B.clickUrl('a/b'), B.chooseUrl(ids.set), B.stateUrl([ids.toggle, 'bad id', ids.read])];
  out.detail = [
    B.detailText(btn(ids.write, 'action', 'write', true)),
    B.detailText(btn(ids.write, 'action', 'write', false, 'Read-only members can use read buttons only.')),
  ];
  out.models = [
    B.buttonModel(btn(ids.toggle, 'toggle', 'write', true), 'on').pressed,
    B.buttonModel(btn(ids.toggle, 'toggle', 'write', true), 'off').pressed,
    B.buttonModel(btn(ids.toggle, 'toggle', 'write', true), null).pressed,
    B.buttonModel(btn(ids.read, 'link', 'read', true)).kind,
  ];
  const reply = { options: [{ id: 'yes', label: 'Yes' }, { id: 'no', label: 'No' }], multi_select: false, locked: false, chosen: [], can_choose: true };
  out.replyModels = [
    B.replyModel(reply, []),
    B.replyModel({ ...reply, multi_select: true }, []).send,
    B.replyModel({ ...reply, multi_select: true }, ['no']).send,
    B.replyModel({ ...reply, locked: true, chosen: ['no'] }, []),
    B.replyModel({ ...reply, locked: true }, []).status,
    B.replyModel({ ...reply, can_choose: false }, []).locked,
  ];

  // Drawing a set: a toggle, a write button disabled with its reason, a read button, a bulk write.
  const slot = document.createElement('div');
  answers.push({ data: { states: { [ids.toggle]: 'on' } } });
  B.draw(slot, view(null, [
    btn(ids.toggle, 'toggle', 'write', true),
    btn(ids.write, 'action', 'write', false, 'Read-only members can use read buttons only.'),
    btn(ids.read, 'action', 'read', true, '', { tool: 'get_document_tags', target: 'doc-2', change: 'runs it' }),
    btn(ids.bulk, 'action', 'write', true),
  ]));
  await settle();
  const buttons = slot.querySelectorAll('.spark-button');
  out.drawn = buttons.map(b => ({ tag: b.tagName, type: b.type, text: b.textContent, id: b.dataset.buttonId,
    disabled: b.getAttribute('aria-disabled'), pressed: b.getAttribute('aria-pressed'), nativeDisabled: b.disabled }));
  out.stateRequest = requests.map(r => r.url);
  const tipOf = (b) => slot.querySelectorAll('.spark-button-detail').find(t => t.id === b.getAttribute('aria-describedby'));
  const disabled = buttons[1];
  out.tipHidden = tipOf(disabled).hidden;
  disabled.focus();
  out.tipOnFocus = [tipOf(disabled).hidden, tipOf(disabled).textContent, tipOf(disabled).getAttribute('role')];
  disabled.fire('keydown', { key: 'Escape' });
  out.tipAfterEscape = tipOf(disabled).hidden;
  buttons[2].fire('mouseenter');
  out.tipOnHover = [tipOf(buttons[2]).hidden, tipOf(buttons[2]).textContent];

  requests.length = 0;
  disabled.fire('click');
  await settle();
  out.disabledClick = requests.length;

  answers.push({ data: { status: 'done', message: '', result: 'tags: draft' } });
  buttons[2].fire('click');
  await settle();
  out.readClick = { requests: requests.map(r => [r.url, r.method, r.body]),
    notice: buttons[2].parentNode.querySelector('.spark-button-notice').textContent };

  requests.length = 0;
  answers.push({ data: { status: 'done', message: '', state: 'off' } });
  buttons[0].fire('click');
  await settle();
  out.toggleClick = [requests[0].body, buttons[0].getAttribute('aria-pressed')];

  requests.length = 0;
  answers.push({ data: { status: 'confirm', message: 'This changes 3 items. Confirm to go ahead.',
    confirmation: { token: 'tok-123', count: 3, expires_in: 300 } } });
  buttons[3].fire('click');
  await settle();
  const box = buttons[3].parentNode.querySelector('.spark-button-confirm');
  out.confirmShown = [box.hidden, box.textContent, globalThis.focused && globalThis.focused.textContent];
  answers.push({ data: { status: 'done', message: '' } });
  box.querySelectorAll('button')[0].fire('click');
  await settle();
  out.confirmRequests = requests.map(r => r.body);

  requests.length = 0;
  answers.push({ ok: false, status: 403, data: { status: 'refused', message: 'The administrator has switched off buttons for update_document_tags.' } });
  buttons[0].fire('click');
  await settle();
  const notice = buttons[0].parentNode.querySelector('.spark-button-notice');
  out.refused = [notice.textContent, notice.classList.contains('failed'), notice.getAttribute('role')];

  // A reply set: one click chooses and hands the label to the send path.
  const rslot = document.createElement('div');
  B.draw(rslot, view(reply));
  const options = rslot.querySelectorAll('.spark-reply-option');
  out.replyDrawn = options.map(o => [o.tagName, o.textContent, o.disabled, o.getAttribute('aria-pressed')]);
  requests.length = 0;
  answers.push({ data: { message: 'No', set: view({ ...reply, locked: true, chosen: ['no'], can_choose: false }) } });
  options[1].fire('click');
  await settle();
  out.chose = [requests.map(r => [r.url, r.body]), sent.slice()];
  const locked = rslot.querySelectorAll('.spark-reply-option');
  out.lockedDrawn = locked.map(o => [o.disabled, o.classList.contains('chosen')]);
  out.lockedStatus = rslot.querySelector('.spark-reply-status').textContent;

  // Multi-select: pick two, then Send.
  const mslot = document.createElement('div');
  B.draw(mslot, view({ ...reply, multi_select: true }));
  const send = () => mslot.querySelector('.spark-reply-send');
  out.sendBefore = send().disabled;
  mslot.querySelectorAll('.spark-reply-option')[0].fire('click');
  mslot.querySelectorAll('.spark-reply-option')[1].fire('click');
  out.pressedAfter = mslot.querySelectorAll('.spark-reply-option').map(o => o.getAttribute('aria-pressed'));
  out.sendAfter = send().disabled;
  requests.length = 0; sent.length = 0;
  answers.push({ data: { message: 'Yes, No', set: view({ ...reply, multi_select: true, locked: true, chosen: ['yes', 'no'], can_choose: false }) } });
  send().fire('click');
  await settle();
  out.multiChose = [requests.map(r => r.body), sent.slice()];

  // A live update redraws a set on screen.
  requests.length = 0;
  answers.push({ data: { set: view({ ...reply, multi_select: true, locked: true, chosen: ['yes'], can_choose: false }) } });
  await B.live('buttons_changed', { set_id: ids.set });
  out.live = requests.map(r => r.url);
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""


def _run() -> dict[str, Any]:
    assert NODE is not None
    ids = {"set": SET, "toggle": TOGGLE, "write": WRITE, "read": READ, "bulk": BULK}
    script = _DOM + _SCRIPT
    done = subprocess.run(
        [NODE, "-e", script, str(BUTTONS_JS), json.dumps(ids)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    result: dict[str, Any] = json.loads(done.stdout.strip().splitlines()[-1])
    return result


@pytest.fixture(scope="module")
def out() -> dict[str, Any]:
    return _run()


pytestmark = needs_node


def test_parsing(out: dict[str, Any]) -> None:
    assert out["parse"] == [{"set": SET, "conversation_id": 7}, None, None, None, None]
    assert out["urls"] == [
        f"/buttons/api/sets/{SET}",
        "/buttons/api/a%2Fb/click",
        f"/buttons/api/{SET}/choose",
        f"/buttons/api/state?ids={TOGGLE},{READ}",
    ]


def test_models(out: dict[str, Any]) -> None:
    assert out["detail"] == [
        'Runs update_document_tags on doc-1: tags: ["x"]',
        'Runs update_document_tags on doc-1: tags: ["x"]. Read-only members can use read buttons only.',
    ]
    assert out["models"] == ["true", "false", "mixed", "action"]
    single, multi_send, multi_picked, locked, moved_on, cannot = out["replyModels"]
    assert single["send"] is None and not single["locked"]
    assert [o["pressed"] for o in single["options"]] == [None, None]
    assert multi_send == {"disabled": True} and multi_picked == {"disabled": False}
    assert locked["locked"] and [o["chosen"] for o in locked["options"]] == [False, True]
    assert locked["status"] == "Chosen" and all(o["disabled"] for o in locked["options"])
    assert moved_on == "Locked: the conversation has moved on"
    assert cannot is True


def test_drawing_and_disabled_states(out: dict[str, Any]) -> None:
    drawn = out["drawn"]
    assert [d["tag"] for d in drawn] == ["BUTTON"] * 4 and {d["type"] for d in drawn} == {"button"}
    assert drawn[1]["text"] == "<b>Tag</b> all"  # text, never markup
    assert [d["disabled"] for d in drawn] == [None, "true", None, None]
    assert not any(d["nativeDisabled"] for d in drawn)  # focusable, so the reason can be read
    assert drawn[0]["pressed"] == "true"  # the state read for the toggle on screen
    assert out["stateRequest"] == [f"/buttons/api/state?ids={TOGGLE}"]


def test_hover_and_focus_detail(out: dict[str, Any]) -> None:
    assert out["tipHidden"] is True
    hidden, text, role = out["tipOnFocus"]
    assert hidden is False and role == "tooltip"
    assert text == (
        'Runs update_document_tags on doc-1: tags: ["x"]. '
        "Read-only members can use read buttons only."
    )
    assert out["tipAfterEscape"] is True
    assert out["tipOnHover"] == [False, "Runs get_document_tags on doc-2: runs it"]


def test_clicks_send_only_the_id(out: dict[str, Any]) -> None:
    assert out["disabledClick"] == 0
    assert out["readClick"]["requests"] == [[f"/buttons/api/{READ}/click", "POST", {}]]
    assert out["readClick"]["notice"] == "tags: draft"
    assert out["toggleClick"] == [{}, "false"]
    shown, text, focused = out["confirmShown"]
    assert shown is False and "3 items" in text and focused == "Confirm (3)"
    assert out["confirmRequests"] == [{}, {"confirmation": "tok-123"}]
    notice, failed, role = out["refused"]
    assert "switched off" in notice and failed is True and role == "status"


def test_reply_sets(out: dict[str, Any]) -> None:
    assert out["replyDrawn"] == [["BUTTON", "Yes", False, None], ["BUTTON", "No", False, None]]
    requests, sent = out["chose"]
    assert requests == [[f"/buttons/api/{SET}/choose", {"options": ["no"]}]] and sent == ["No"]
    assert out["lockedDrawn"] == [[True, False], [True, True]]
    assert out["lockedStatus"] == "Chosen"
    assert out["sendBefore"] is True and out["sendAfter"] is False
    assert out["pressedAfter"] == ["true", "true"]
    assert out["multiChose"] == [[{"options": ["yes", "no"]}], ["Yes, No"]]
    assert out["live"] == [f"/buttons/api/sets/{SET}"]


def test_static_guarantees() -> None:
    source = BUTTONS_JS.read_text(encoding="utf-8")
    assert "innerHTML" not in source and "insertAdjacentHTML" not in source
    assert "eval(" not in source
    urls = set(re.findall(r"`(/[^`$]*)", source)) | set(re.findall(r"'(/[a-z][^']*)'", source))
    assert urls and all(u.startswith("/buttons/api/") for u in urls), urls
    chat = CHAT_JS.read_text(encoding="utf-8")
    assert "BUTTONS_TOOL = 'add_buttons'" in chat and "SparkButtons.fill(slot, text)" in chat
    assert "_placeButtonsUnder(" in chat and "window.sparkSendReply" in chat
    html = CHAT_HTML.read_text(encoding="utf-8")
    assert '<script src="/static/js/buttons.js"></script>' in html
    assert "/static/css/buttons.css" in html
    share = SHARE_JS.read_text(encoding="utf-8")
    assert "'buttons_changed'" in share and "SparkButtons.live(kind, data)" in share
