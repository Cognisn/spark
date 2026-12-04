"""Server-side rendering of charts and diagrams in a real headless browser.

The browser is the one :func:`tests.test_preview_renderers.chromium` finds
(``SPARK_TEST_CHROMIUM`` names one), given to the renderer as its configured path.

* A bar chart, a line chart and a flowchart render to PNGs of the expected pixel size,
  drawn (not blank), with the theme's background.
* A diagram Mermaid cannot draw reports Mermaid's message, quickly, never a hang.
* A hostile label does not run (Mermaid's strict level).
* Nothing leaves the browser: a navigation, a fetch, an image and a new window aimed at
  a server on this machine never reach it; the intercepted requests are refused and
  recorded, and without the interception the resolver rule and the proxy still
  refuse them.
* The time limit ends a render that runs too long, and a page that never answers, with
  :class:`RenderTimeout`; the browser and its helpers are gone afterwards.
* Every browser a test starts is stopped (its process has exited).
"""

from __future__ import annotations

import asyncio
import io
import os
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler
from typing import Any

import pytest
from PIL import Image

from spark.charts.artefact import Chart, Diagram
from spark.rendering.render import (
    RenderFailed,
    RenderOptions,
    RenderSettings,
    RenderTimeout,
    Session,
    render_png,
    run_confined,
)
from tests.browser_server import BrowserTestServer
from tests.test_charts_definition import make
from tests.test_preview_renderers import BROWSER

pytestmark = [
    pytest.mark.skipif(BROWSER is None, reason="no Chromium is installed"),
    pytest.mark.timeout(240),
]

FLOWCHART = (
    "flowchart TD\n"
    '  A["Start"] --> B{Gate green?}\n'
    "  B -->|yes| C[Stamp]\n  B -->|no| D[Fix]\n  D --> A"
)


def settings(**changes: Any) -> RenderSettings:
    assert BROWSER is not None
    values: dict[str, Any] = {"browser": BROWSER, "time_limit": 90.0}
    values.update(changes)
    return RenderSettings(**values)


def pixels(png: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(png))
    image.load()
    return image.convert("RGB")


def colours(image: Image.Image) -> int:
    return len(image.resize((200, 120)).getcolors(200 * 120) or [])


def test_a_bar_chart_renders_at_the_document_size() -> None:
    chart = Chart("Units sold by quarter", "Two regions, stacked.", make("bar"))
    done = render_png(chart, RenderOptions(width=1200, scale=2), settings())
    assert (done.width, done.height) == (2400, 1440)
    image = pixels(done.png)
    assert image.size == (2400, 1440)
    assert image.getpixel((2, 2)) == (255, 255, 255)  # the white export background
    assert colours(image) > 20  # bars, axes and text, not a blank page
    assert done.pid is not None and not _alive(done.pid)
    assert _group(done.pid) == []  # and no helper it started


def test_a_line_chart_renders_at_another_size_and_theme() -> None:
    chart = Chart("Sales by region", "", make("line"))
    done = render_png(
        chart, RenderOptions(width=800, height=400, scale=1, theme="dark"), settings()
    )
    assert (done.width, done.height) == (800, 400)
    image = pixels(done.png)
    assert image.getpixel((2, 2)) == (0x0C, 0x14, 0x28)  # the dark theme's background
    assert colours(image) > 10


def test_a_flowchart_renders_at_its_natural_size_within_the_width() -> None:
    diagram = Diagram("Release flow", "How a merge reaches a stamp.", FLOWCHART)
    natural = render_png(diagram, RenderOptions(width=1200, scale=2), settings())
    assert 320 < natural.css_width < 1200  # drawn at its own size, never enlarged
    assert (natural.width, natural.height) == (
        round(natural.css_width * 2),
        round(natural.css_height * 2),
    )
    image = pixels(natural.png)
    assert image.size == (natural.width, natural.height)
    assert image.getpixel((2, 2)) == (255, 255, 255)
    assert colours(image) > 10
    again = render_png(diagram, RenderOptions(width=1200, scale=2), settings())
    assert (again.width, again.height) == (natural.width, natural.height)


def test_a_wider_flowchart_is_shrunk_to_the_width() -> None:
    diagram = Diagram("Release flow", "How a merge reaches a stamp.", FLOWCHART)
    natural = render_png(diagram, RenderOptions(width=1200, scale=1), settings())
    fitted = render_png(diagram, RenderOptions(width=320, scale=2), settings())
    assert fitted.css_width == 320
    assert fitted.width == 640
    expected = round(natural.css_height * 320 / natural.css_width)
    assert abs(fitted.css_height - expected) <= 1
    assert fitted.height == round(fitted.css_height * 2)


def test_a_failing_diagram_reports_mermaids_error() -> None:
    broken = Diagram("Broken", "", "flowchart TD\n  A --> B -->\n  ((( C")
    start = time.monotonic()
    with pytest.raises(RenderFailed) as info:
        render_png(broken, settings=settings())
    assert time.monotonic() - start < 60
    message = str(info.value)
    assert message.startswith("Mermaid could not draw the diagram:")
    assert "\n" not in message
    assert len(message) < 400


def test_a_hostile_label_never_runs() -> None:
    hostile = Diagram(
        "Hostile",
        "",
        'flowchart TD\n  A["<img src=x onerror=document.title=1>Start"] --> B[End]',
    )

    async def work(session: Session) -> Any:
        await session.draw(hostile, RenderOptions(width=600, scale=1))
        return await session.evaluate("[document.title, !!document.querySelector('img')]")

    title, has_image = asyncio.run(run_confined(settings(), work))
    assert title != "1"
    assert has_image is False


# -- The network -----------------------------------------------------------------------


class _Watched:
    """A server on this machine that counts every request it is sent."""

    def __init__(self) -> None:
        self.hits: list[str] = []
        hits = self.hits

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                hits.append(self.path)
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(b"reached")

        self.server = BrowserTestServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"


@pytest.fixture
def watched() -> Iterator[_Watched]:
    server = _Watched()
    yield server
    server.server.shutdown()
    server.server.server_close()


def _escape_attempts(target: _Watched) -> str:
    return f"""(async () => {{
        const tried = [];
        try {{ await fetch({target.url("/fetch")!r}); tried.push('fetch reached'); }}
        catch (err) {{ tried.push('fetch refused'); }}
        const image = new Image();
        await new Promise(done => {{
            image.onload = () => {{ tried.push('image reached'); done(); }};
            image.onerror = () => {{ tried.push('image refused'); done(); }};
            image.src = {target.url("/image.png")!r};
        }});
        const opened = window.open({target.url("/window")!r});
        tried.push(opened ? 'window opened' : 'window refused');
        return tried;
    }})()"""


async def _navigate_away(session: Session, target: _Watched) -> None:
    await session.evaluate(f"location.href = {target.url('/navigate')!r}; true")
    await asyncio.sleep(2)


def test_the_page_reaches_nothing_and_the_refusals_are_recorded(
    watched: _Watched,
) -> None:
    async def work(session: Session) -> tuple[Any, list[str]]:
        tried = await session.evaluate(_escape_attempts(watched))
        await _navigate_away(session, watched)
        return tried, list(session.refused)

    tried, refused = asyncio.run(run_confined(settings(), work))
    assert "fetch refused" in tried and "image refused" in tried
    assert "window refused" in tried
    # The navigation is not stopped by the page's policy: the interception refuses it.
    assert watched.url("/navigate") in refused
    time.sleep(1)
    assert watched.hits == []


def test_without_the_interception_the_resolver_and_proxy_still_refuse(watched: _Watched) -> None:
    async def work(session: Session) -> list[str]:
        await _navigate_away(session, watched)
        return list(session.refused)

    refused = asyncio.run(run_confined(settings(), work, _intercept=False))
    assert refused == []
    time.sleep(1)
    assert watched.hits == []


# -- The time limit --------------------------------------------------------------------


def test_the_time_limit_ends_a_page_that_never_answers() -> None:
    pids: list[int] = []

    async def work(session: Session) -> Any:
        pids.append(session.pid)
        return await session.evaluate("new Promise(() => {})")

    start = time.monotonic()
    with pytest.raises(RenderTimeout) as info:
        asyncio.run(run_confined(settings(time_limit=8.0), work))
    took = time.monotonic() - start
    assert took < 8.0 + 20, took
    assert "8" in str(info.value)
    assert pids and not _alive(pids[0])
    assert _group(pids[0]) == []


def test_the_time_limit_ends_a_render_that_takes_too_long() -> None:
    diagram = Diagram("Release flow", "", FLOWCHART)
    start = time.monotonic()
    with pytest.raises(RenderTimeout):
        render_png(diagram, settings=settings(time_limit=0.3))
    assert time.monotonic() - start < 20


def _alive(pid: int) -> bool:
    if os.name == "nt":  # pragma: no cover - the gate runs on Linux
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # pragma: no cover
        return True
    # A zombie is gone for our purposes only once reaped; Popen.wait reaps it.
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii") as stat:
            return stat.read().split(")")[-1].split()[0] != "Z"
    except FileNotFoundError:  # pragma: no cover - no /proc (macOS)
        return True


def _group(pid: int) -> list[int]:
    """The live processes in the process group the browser ``pid`` led."""
    if not os.path.isdir("/proc"):  # pragma: no cover - the gate runs on Linux
        return []
    found = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/stat", encoding="ascii", errors="replace") as stat:
                fields = stat.read().rsplit(")", 1)[-1].split()
        except OSError:
            continue
        if fields[0] != "Z" and int(fields[2]) == pid:
            found.append(int(entry))
    return found
