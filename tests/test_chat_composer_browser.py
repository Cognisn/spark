"""The chat prompt box and its AI disclaimer in a real browser (SC4 and SC5).

A headless Chromium opens the real chat page, as the application serves it, and a small
script drives the prompt box the way a user does: typing, a new line, a paste, a value set
by script, a long text, deleting and sending. After each step it records the box's height,
whether it scrolls inside, and where the controls and the disclaimer sit.

* The disclaimer reads "Spark utilises AI and can make mistakes. Check all findings and
  claims.", sits below the prompt box (under the canned prompts drop-down), on one line, small, muted and centred,
  readable in light and dark and on a phone, and covers no control.
* The prompt box starts at its usual height, grows with its content (typing, a new line, a
  paste, a value set by script) up to 40% of the window or 12 lines, whichever is smaller,
  then scrolls inside; it shrinks as text is removed and returns to its start height after
  a send. The send button and the other controls stay in place and usable.
* Mutation checks (run by hand, recorded in the session summary): no cap, no reset after a
  send and no disclaimer must each fail a test here.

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

DISCLAIMER = "Spark utilises AI and can make mistakes. Check all findings and claims."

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
  const box = el => {
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return { left: r.left, top: r.top, right: r.right, bottom: r.bottom,
             width: r.width, height: r.height };
  };
  const meets = (a, b) => !!(a && b) && a.left < b.right - 0.5 && b.left < a.right - 0.5 &&
    a.top < b.bottom - 0.5 && b.top < a.bottom - 0.5;
  function opaqueBackground(el) {
    for (let e = el; e; e = e.parentElement) {
      const c = getComputedStyle(e).backgroundColor;
      if (c !== 'rgba(0, 0, 0, 0)' && c !== 'transparent') return c;
    }
    return 'rgb(255, 255, 255)';
  }
  const lines = n => Array.from({ length: n }, (_, i) => 'line ' + (i + 1)).join('\n');
  function measure() {
    const input = document.getElementById('chat-input');
    const style = getComputedStyle(input);
    const parts = { send: box(document.getElementById('btn-send')),
      attach: box(document.getElementById('btn-attach')),
      input: box(input), note: box(document.getElementById('chat-disclaimer')) };
    return {
      height: input.getBoundingClientRect().height,
      scrollHeight: input.scrollHeight, clientHeight: input.clientHeight,
      scrolls: input.scrollHeight > input.clientHeight + 1,
      overflowY: style.overflowY, value: input.value.length,
      boxes: parts,
      clashes: ['send', 'attach'].filter(k => meets(parts[k], parts.note) || meets(parts[k], parts.input)),
      inWindow: ['send', 'attach'].every(k => parts[k] && parts[k].top >= 0 &&
        parts[k].bottom <= window.innerHeight && parts[k].right <= window.innerWidth),
    };
  }
  async function step(name, change) {
    const input = document.getElementById('chat-input');
    change(input);
    await frame();
    out.steps[name] = measure();
  }
  const typed = (input, text) => {
    input.value = text;
    input.dispatchEvent(new Event('input', { bubbles: true }));
  };
  async function run() {
    try {
      out.history = !!(await wait(() =>
        document.getElementById('chat-messages').textContent.includes('Here is your chart.'), 90000));
      // The chart card opens the side panel once drawn; measure after the layout settles.
      await wait(() => document.querySelector('.chart-card .chart-card-canvas[data-drawn]'), 90000);
      await wait(() => false, 1500);
      const input = document.getElementById('chat-input');
      const style = getComputedStyle(input);
      const pad = parseFloat(style.paddingTop) + parseFloat(style.paddingBottom);
      const border = parseFloat(style.borderTopWidth) + parseFloat(style.borderBottomWidth);
      let leading = parseFloat(style.lineHeight);
      if (!leading) leading = parseFloat(style.fontSize) * 1.5;
      out.limits = { window: window.innerHeight,
        cap: Math.min(0.4 * window.innerHeight, 12 * leading + pad + border), leading, pad, border };
      const note = document.getElementById('chat-disclaimer');
      if (note) {
        const ns = getComputedStyle(note);
        const probe = document.createElement('span');
        probe.textContent = 'A';
        probe.style.cssText = 'position:absolute;visibility:hidden;font:' + ns.font;
        document.body.appendChild(probe);
        const oneLine = probe.getBoundingClientRect().height;
        probe.remove();
        const container = note.closest('.chat-input-container');
        const form = document.getElementById('chat-form');
        out.note = { text: note.textContent.trim(), fontSize: parseFloat(ns.fontSize),
          rootSize: parseFloat(getComputedStyle(document.documentElement).fontSize),
          align: ns.textAlign, color: ns.color, background: opaqueBackground(note),
          opacity: ns.opacity, inputColor: getComputedStyle(document.getElementById('chat-input')).color, display: ns.display, hidden: note.hidden,
          dismissable: !!note.querySelector('button, [role=button], .btn-close'),
          lines: Math.round(note.getBoundingClientRect().height / oneLine),
          box: box(note), form: box(form), container: box(container),
          picker: box(document.getElementById('canned-picker')),
          previous: note.previousElementSibling && note.previousElementSibling.id };
      }
      out.steps.start = measure();
      await step('typed', i => typed(i, lines(3)));
      await step('newline', i => typed(i, lines(3) + '\n'));
      await step('paste', i => typed(i, lines(6)));
      await step('script', i => { i.value = lines(8); });
      await step('long', i => typed(i, lines(60)));
      await step('shrunk', i => typed(i, lines(2)));
      await step('emptied', i => typed(i, ''));
      await step('regrown', i => typed(i, lines(7)));
      window.sendMessageWithSSE = () => {};
      await step('sent', () => handleSubmit(new Event('submit')));
      out.sentValue = input.value;
    } catch (err) {
      out.errors.push(String(err && err.stack || err));
    }
    out.theme = document.documentElement.getAttribute('data-bs-theme');
    await fetch('/__report', { method: 'POST', body: JSON.stringify(out) });
  }
  window.addEventListener('load', () => setTimeout(run, 0));
})();
</script>
"""


def read(
    chat: tuple[TestClient, int],
    monkeypatch: pytest.MonkeyPatch,
    theme: str,
    mode: str,
    size: str,
) -> dict[str, Any]:
    monkeypatch.setattr(page, "PROBE", PROBE)
    report = page.open_page(*chat, theme, mode, size)
    assert report["errors"] == []
    assert report["history"] is True
    return report


@pytest.fixture(scope="module")
def tall(chat_client: tuple[TestClient, int]) -> dict[str, Any]:  # noqa: F811
    with pytest.MonkeyPatch.context() as patch:
        return read(chat_client, patch, "dark", "desktop", "1400,1000")


@pytest.fixture(scope="module")
def short(chat_client: tuple[TestClient, int]) -> dict[str, Any]:  # noqa: F811
    with pytest.MonkeyPatch.context() as patch:
        return read(chat_client, patch, "light", "desktop", "1400,500")


@pytest.fixture(scope="module")
def phone(chat_client: tuple[TestClient, int]) -> dict[str, Any]:  # noqa: F811
    with pytest.MonkeyPatch.context() as patch:
        return read(chat_client, patch, "light", "phone", "390,844")


def reports(request: pytest.FixtureRequest, which: str) -> dict[str, Any]:
    report: dict[str, Any] = request.getfixturevalue(which)
    return report


# --- The disclaimer -------------------------------------------------------------------


@pytest.mark.parametrize("which", ["tall", "short", "phone"])
def test_the_disclaimer_sits_directly_below_the_prompt_box(
    which: str, request: pytest.FixtureRequest
) -> None:
    report = reports(request, which)
    note = report.get("note")
    assert note is not None, "the chat page has no disclaimer"
    assert note["text"] == DISCLAIMER
    # The canned prompts drop-down (SC15) sits between the prompt box and the disclaimer
    assert note["previous"] == "canned-picker"
    assert note["picker"]["top"] >= note["form"]["bottom"] - 0.5
    assert note["picker"]["top"] - note["form"]["bottom"] < 24
    assert note["box"]["top"] >= note["picker"]["bottom"] - 0.5
    assert note["box"]["top"] - note["picker"]["bottom"] < 24
    start = report["steps"]["start"]["boxes"]
    assert start["note"]["top"] >= start["input"]["bottom"] - 0.5


@pytest.mark.parametrize(
    ("which", "theme"), [("tall", "dark"), ("short", "light"), ("phone", "light")]
)
def test_the_disclaimer_is_one_small_muted_centred_line(
    which: str, theme: str, request: pytest.FixtureRequest
) -> None:
    report = reports(request, which)
    assert report["theme"] == theme
    note = report["note"]
    # One line wherever it fits; on a 390 pixel phone the sentence cannot fit one line at a
    # readable size, so it wraps to two there (recorded as a decision).
    assert note["lines"] <= (2 if which == "phone" else 1), "the disclaimer wraps"
    assert note["align"] == "center"
    assert note["fontSize"] <= 0.8125 * note["rootSize"], "the disclaimer is not small"
    assert note["fontSize"] >= 0.625 * note["rootSize"], "the disclaimer is too small to read"
    assert note["hidden"] is False
    assert note["display"] != "none"
    assert float(note["opacity"]) >= 0.6, "the disclaimer is too faint"
    assert note["dismissable"] is False
    centre = (note["box"]["left"] + note["box"]["right"]) / 2
    middle = (note["container"]["left"] + note["container"]["right"]) / 2
    assert abs(centre - middle) < 2, "the disclaimer is not centred in the prompt area"


def _channels(colour: str) -> list[float]:
    inner = colour[colour.index("(") + 1 : colour.index(")")]
    return [float(p) for p in inner.replace("/", ",").replace(" ", ",").split(",") if p]


def _luminance(colour: str, behind: str | None = None) -> float:
    """Relative luminance of a colour, composited over ``behind`` when it is translucent."""

    def lin(v: float) -> float:
        v /= 255
        return v / 12.92 if v <= 0.03928 else float(((v + 0.055) / 1.055) ** 2.4)

    values = _channels(colour)
    rgb = values[:3]
    if len(values) > 3 and behind is not None:
        back = _channels(behind)[:3]
        rgb = [v * values[3] + b * (1 - values[3]) for v, b in zip(rgb, back, strict=True)]
    r, g, b = (lin(v) for v in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


@pytest.mark.parametrize("which", ["tall", "short"])
def test_the_disclaimer_is_readable_but_muted(which: str, request: pytest.FixtureRequest) -> None:
    note = reports(request, which)["note"]
    fore = _luminance(note["color"], note["background"])
    back = _luminance(note["background"])
    ratio = (max(fore, back) + 0.05) / (min(fore, back) + 0.05)
    assert ratio >= 3.0, f"contrast {ratio:.2f}"
    assert ratio <= 12.0, f"contrast {ratio:.2f} is not muted"
    assert note["color"] != note["inputColor"], "the disclaimer is as strong as the prompt text"


@pytest.mark.parametrize("which", ["tall", "short", "phone"])
def test_the_disclaimer_hides_no_control_at_any_height(
    which: str, request: pytest.FixtureRequest
) -> None:
    for name, step in reports(request, which)["steps"].items():
        assert step["clashes"] == [], f"{name}: {step['clashes']}"
        assert step["inWindow"] is True, name
        assert (
            step["boxes"]["note"]["bottom"] <= reports(request, which)["limits"]["window"] + 1
        ), name


# --- The prompt box grows -------------------------------------------------------------


@pytest.mark.parametrize("which", ["tall", "short", "phone"])
def test_the_prompt_box_grows_with_each_kind_of_input(
    which: str, request: pytest.FixtureRequest
) -> None:
    report = reports(request, which)
    steps = report["steps"]
    start = steps["start"]["height"]
    for first, second in [("typed", "paste"), ("paste", "script")]:
        assert steps[first]["height"] > start, first
        assert steps[second]["height"] >= steps[first]["height"], second
    assert steps["newline"]["height"] > steps["typed"]["height"], "Shift+Return did not grow it"
    assert steps["paste"]["height"] > steps["typed"]["height"]
    assert (
        steps["script"]["height"] > steps["typed"]["height"]
    ), "a value set by script did not grow it"
    assert steps["script"]["height"] >= steps["paste"]["height"]
    if steps["paste"]["height"] < report["limits"]["cap"] - 2:
        assert steps["script"]["height"] > steps["paste"]["height"]
    assert steps["typed"]["scrolls"] is False


@pytest.mark.parametrize("which", ["tall", "short", "phone"])
def test_the_prompt_box_stops_at_its_cap_and_scrolls_inside(
    which: str, request: pytest.FixtureRequest
) -> None:
    report = reports(request, which)
    cap = report["limits"]["cap"]
    long = report["steps"]["long"]
    assert long["height"] <= cap + 1, f"{long['height']} is over the cap {cap}"
    assert long["height"] >= cap - 2, f"{long['height']} did not reach the cap {cap}"
    assert long["scrolls"] is True
    assert long["overflowY"] in ("auto", "scroll")
    assert long["scrollHeight"] > long["clientHeight"]


def test_the_cap_is_forty_percent_of_a_short_window_and_twelve_lines_of_a_tall_one(
    tall: dict[str, Any], short: dict[str, Any]
) -> None:
    assert short["limits"]["cap"] == pytest.approx(0.4 * short["limits"]["window"])
    assert tall["limits"]["cap"] < 0.4 * tall["limits"]["window"]
    assert short["steps"]["long"]["height"] < tall["steps"]["long"]["height"]


@pytest.mark.parametrize("which", ["tall", "short", "phone"])
def test_the_prompt_box_shrinks_as_text_is_removed(
    which: str, request: pytest.FixtureRequest
) -> None:
    steps = reports(request, which)["steps"]
    assert steps["shrunk"]["height"] < steps["long"]["height"]
    assert steps["shrunk"]["scrolls"] is False
    assert steps["emptied"]["height"] == pytest.approx(steps["start"]["height"], abs=1)
    assert steps["regrown"]["height"] > steps["emptied"]["height"]


@pytest.mark.parametrize("which", ["tall", "short", "phone"])
def test_the_prompt_box_returns_to_its_start_height_after_a_send(
    which: str, request: pytest.FixtureRequest
) -> None:
    report = reports(request, which)
    assert report["sentValue"] == ""
    assert report["steps"]["regrown"]["height"] > report["steps"]["start"]["height"] + 20
    assert report["steps"]["sent"]["height"] == pytest.approx(
        report["steps"]["start"]["height"], abs=1
    )


@pytest.mark.parametrize("which", ["tall", "short", "phone"])
def test_the_controls_stay_in_place_and_usable_while_it_grows(
    which: str, request: pytest.FixtureRequest
) -> None:
    steps = reports(request, which)["steps"]
    start = steps["start"]["boxes"]
    for name, step in steps.items():
        boxes = step["boxes"]
        assert boxes["send"]["left"] == pytest.approx(start["send"]["left"], abs=1), name
        assert boxes["send"]["width"] == pytest.approx(start["send"]["width"], abs=1), name
        assert boxes["attach"]["left"] == pytest.approx(start["attach"]["left"], abs=1), name
        # Controls stay level with the bottom edge of the box, as at the start.
        assert boxes["send"]["bottom"] == pytest.approx(boxes["input"]["bottom"], abs=2), name
