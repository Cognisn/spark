"""Rendering a chart or diagram artefact to a PNG, with a confined headless browser.

:func:`render_png` takes a stored chart or diagram (:class:`spark.charts.artefact.Chart`
or :class:`~spark.charts.artefact.Diagram`) and answers a :class:`Rendered`: the PNG
and its pixel size. It draws exactly what the chat page's Save as PNG draws: the option
SPARK built for export (:func:`spark.charts.artefact.payload`) on ECharts, or the
diagram on Mermaid with SPARK's one configuration (strict security level, HTML labels
off), framed with its title and caption, all from the bundled scripts.

Each render starts its own browser with a fresh profile in a throwaway folder and stops
it (and every helper process it started) afterwards. The browser:

* runs as SPARK's own user (never root), headless, with no extensions and an
  environment that carries none of SPARK's;
* reaches nothing: every request it makes is intercepted and answered only from the
  bundled assets (:mod:`spark.rendering.page`) or refused, it resolves no name, a
  request that escaped the interception would go to a proxy that does not exist, and
  the page's policy allows no connection;
* has a time limit (:attr:`RenderSettings.time_limit`) for the whole render, start to
  PNG, after which it is stopped and :class:`RenderTimeout` raised; and a size limit
  (:data:`MAX_PIXELS`, :data:`MAX_PNG_BYTES`).

At most :data:`CONCURRENT` renders run at once in a process. :func:`render_png` is
synchronous (for worker threads; never call it on an event loop);
:func:`render_png_async` runs it on a thread.
"""

from __future__ import annotations

import asyncio
import base64
import json
import math
import shutil
import struct
import subprocess
import tempfile
import threading
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, TypeVar

import aiohttp

from spark.charts.artefact import Chart, Diagram, diagram_source, payload
from spark.charts.draw_reports import clean_error
from spark.charts.theme import THEMES, theme_named
from spark.charts.validate import ChartRefused
from spark.rendering import browser, page
from spark.rendering.devtools import DevTools, DevToolsError
from spark.rendering.errors import (
    BrowserUnavailable,
    RenderError,
    RenderFailed,
    RenderTimeout,
    RenderTooLarge,
)
from spark.settings_values import SettingsLike, coerce_bool

__all__ = [
    "CONCURRENT",
    "MAX_PIXELS",
    "MAX_PNG_BYTES",
    "BrowserUnavailable",
    "RenderError",
    "RenderFailed",
    "RenderOptions",
    "RenderSettings",
    "RenderTimeout",
    "RenderTooLarge",
    "Rendered",
    "Session",
    "configure",
    "configured_settings",
    "png_size",
    "render_png",
    "render_png_async",
    "reset",
    "run_confined",
    "settings_from",
]

T = TypeVar("T")

# The size limit: the pixels of one image, and the bytes of its PNG.
MAX_PIXELS: Final = 40_000_000
MAX_PNG_BYTES: Final = 32 * 1024 * 1024
# Renders at once in one process (each is a browser).
CONCURRENT: Final = 2
# A chart's height for its width when none is given: the page's saved image, 1200 by 720.
CHART_RATIO: Final = 0.6
# How much of the browser's own output is looked at when it fails to start.
_LOG_TAIL: Final = 300

_PNG_SIGNATURE: Final = b"\x89PNG\r\n\x1a\n"
_slots = threading.BoundedSemaphore(CONCURRENT)


@dataclass(frozen=True)
class RenderOptions:
    """How large to render.

    ``width`` is in CSS pixels (320 to 2400): a chart is drawn at exactly this width, and
    ``height`` (200 to 2400; by default 60% of the width, as the page's saved image); a
    diagram is drawn at its natural size and shrunk to this width when it is wider.
    ``scale`` (1 to 3) multiplies both into the PNG's pixels: 2 suits documents.
    ``theme`` is ``light`` (the page's default for saved images, on white) or ``dark``.
    """

    width: int = 1200
    scale: float = 2.0
    theme: str = "light"
    height: int | None = None

    def __post_init__(self) -> None:
        if not 320 <= self.width <= 2400:
            raise ValueError("width must be from 320 to 2400 pixels")
        if self.height is not None and not 200 <= self.height <= 2400:
            raise ValueError("height must be from 200 to 2400 pixels")
        if not 1 <= self.scale <= 3:
            raise ValueError("scale must be from 1 to 3")
        if self.theme not in THEMES:
            raise ValueError(f"theme must be one of {', '.join(sorted(THEMES))}")

    @property
    def chart_height(self) -> int:
        """A chart's height in CSS pixels."""
        return self.height if self.height is not None else round(self.width * CHART_RATIO)


@dataclass(frozen=True)
class RenderSettings:
    """The deployment's settings (``rendering.*``; see :func:`settings_from`).

    ``browser`` is a path to Chrome, Chromium or Edge (otherwise an installed one is
    found); ``sandbox`` False turns the browser's own sandbox off (only the container
    image does, where the container confines it); ``time_limit`` is in seconds.
    """

    browser: str | None = None
    sandbox: bool = True
    time_limit: float = 30.0


@dataclass(frozen=True)
class Rendered:
    """A rendered image: the PNG, its size in pixels and in CSS pixels."""

    png: bytes
    width: int
    height: int
    css_width: float
    css_height: float
    # The browser process that drew it (stopped before this was returned).
    pid: int | None = field(default=None, compare=False)


def _setting(settings: SettingsLike | Mapping[str, Any], key: str) -> Any:
    value = settings.get(key)
    if value is None and isinstance(settings, Mapping):
        node: Any = settings
        for part in key.split("."):
            node = node.get(part) if isinstance(node, Mapping) else None
        value = node
    return value


def settings_from(settings: SettingsLike | Mapping[str, Any]) -> RenderSettings:
    """The render settings from SPARK's configuration (konfig, or the config dict).

    ``rendering.browser`` (a path), ``rendering.sandbox`` (a boolean, default true) and
    ``rendering.time_limit`` (seconds, more than 0 and at most 600, default 30). Raises
    ValueError naming the key for a value that cannot be read.
    """
    found = _setting(settings, "rendering.browser")
    path = str(found).strip() if found is not None else ""
    sandbox = coerce_bool(_setting(settings, "rendering.sandbox"), "rendering.sandbox", True)
    raw = _setting(settings, "rendering.time_limit")
    limit = RenderSettings.time_limit
    if raw is not None:
        try:
            limit = float(raw)
        except (TypeError, ValueError):
            raise ValueError("setting rendering.time_limit must be a number of seconds") from None
        if not 0 < limit <= 600:
            raise ValueError("setting rendering.time_limit must be more than 0 and at most 600")
    return RenderSettings(browser=path or None, sandbox=sandbox, time_limit=limit)


# The deployment's settings, recorded at start-up and read at each render (as the file
# area reads its settings), so a document tool needs nothing passed to it.
_source: SettingsLike | Mapping[str, Any] | None = None


def configure(settings: SettingsLike | Mapping[str, Any]) -> None:
    """Record the settings ``rendering.*`` is read from (called once at start-up)."""
    global _source
    _source = settings


def reset() -> None:
    """Forget the recorded settings (tests only)."""
    global _source
    _source = None


def configured_settings() -> RenderSettings:
    """The render settings from the recorded settings, or the defaults when none were.

    Raises ValueError naming the key for a value that cannot be read (see
    :func:`settings_from`).
    """
    return RenderSettings() if _source is None else settings_from(_source)


def png_size(data: bytes) -> tuple[int, int]:
    """A PNG's width and height in pixels, from its header."""
    if len(data) < 24 or not data.startswith(_PNG_SIGNATURE) or data[12:16] != b"IHDR":
        raise RenderError("The browser did not produce a PNG image.")
    width, height = struct.unpack(">II", data[16:24])
    return int(width), int(height)


class Session:
    """One confined browser page: what :func:`run_confined` hands its work.

    ``refused`` lists every URL the browser asked for and was refused.
    """

    def __init__(self, devtools: DevTools, pid: int, *, intercept: bool) -> None:
        self.devtools = devtools
        self.pid = pid
        self.refused: list[str] = []
        self._intercept = intercept
        self._loaded = asyncio.Event()

    async def _answer(self, params: dict[str, Any]) -> None:
        request_id = params["requestId"]
        url = str(params.get("request", {}).get("url", ""))
        found = page.asset(url)
        try:
            if found is None:
                self.refused.append(url)
                await self.devtools.call(
                    "Fetch.failRequest",
                    {"requestId": request_id, "errorReason": "BlockedByClient"},
                )
                return
            await self.devtools.call(
                "Fetch.fulfillRequest",
                {
                    "requestId": request_id,
                    "responseCode": 200,
                    "responseHeaders": [{"name": k, "value": v} for k, v in found.headers],
                    "body": base64.b64encode(found.body).decode("ascii"),
                },
            )
        except DevToolsError:
            pass  # the page went away (a navigation, or the end of the render)

    async def _on_load(self, params: dict[str, Any]) -> None:
        self._loaded.set()

    async def open(self) -> None:
        """Intercept every request, then load the render page."""
        if not self._intercept:
            return
        self.devtools.on("Fetch.requestPaused", self._answer)
        self.devtools.on("Page.loadEventFired", self._on_load)
        await self.devtools.call(
            "Fetch.enable",
            {"patterns": [{"urlPattern": "*", "requestStage": "Request"}]},
        )
        await self.devtools.call("Page.enable")
        answer = await self.devtools.call("Page.navigate", {"url": page.ORIGIN + "/"})
        if answer.get("errorText"):
            raise RenderError("The render page could not be loaded.")
        await self._loaded.wait()

    async def evaluate(self, expression: str) -> Any:
        """The value of ``expression`` in the page (a promise is awaited)."""
        answer = await self.devtools.call(
            "Runtime.evaluate",
            {"expression": expression, "awaitPromise": True, "returnByValue": True},
        )
        if "exceptionDetails" in answer:
            details = answer["exceptionDetails"]
            text = details.get("exception", {}).get("description") or details.get("text", "")
            raise RenderFailed(f"The render page failed: {clean_error(text)}")
        return answer.get("result", {}).get("value")

    async def _viewport(self, width: int, height: int, scale: float) -> None:
        await self.devtools.call(
            "Emulation.setDeviceMetricsOverride",
            {
                "width": width,
                "height": height,
                "deviceScaleFactor": scale,
                "mobile": False,
            },
        )

    async def draw(self, artefact: Chart | Diagram, options: RenderOptions) -> dict[str, float]:
        """Draw ``artefact`` on the page; answers the box (CSS pixels) to capture."""
        if isinstance(artefact, Diagram):
            try:
                diagram_source(artefact.source)
            except ChartRefused as exc:
                raise RenderFailed(str(exc)) from exc
        body = payload(artefact, theme_named(options.theme), export=True)
        kind = "chart" if isinstance(artefact, Chart) else "diagram"
        height = options.chart_height if kind == "chart" else 1000
        await self._viewport(options.width, height, options.scale)
        job = {"kind": kind, "payload": body, "width": options.width, "height": height}
        answer = await self.evaluate(f"SparkRender.draw({json.dumps(job)})")
        if not isinstance(answer, dict) or not answer.get("ok"):
            error = clean_error(answer.get("error") if isinstance(answer, dict) else "")
            what = "Mermaid could not draw the diagram" if kind == "diagram" else "The chart failed"
            raise RenderFailed(f"{what}: {error or 'no reason given'}")
        box = answer["box"]
        return {k: float(box[k]) for k in ("x", "y", "width", "height")}

    async def capture(self, box: dict[str, float], scale: float) -> tuple[bytes, int, int]:
        """A PNG of ``box`` at ``scale``, within the size limit; with its CSS size."""
        width, height = math.ceil(box["width"]), math.ceil(box["height"])
        if width < 1 or height < 1:
            raise RenderFailed("Nothing was drawn.")
        if round(width * scale) * round(height * scale) > MAX_PIXELS:
            raise RenderTooLarge(
                f"The image would be {round(width * scale)} by {round(height * scale)} pixels, "
                f"more than the limit of {MAX_PIXELS:,} pixels; use a smaller scale or width."
            )
        await self._viewport(math.ceil(box["x"]) + width, math.ceil(box["y"]) + height, scale)
        shot = await self.devtools.call(
            "Page.captureScreenshot",
            {
                "format": "png",
                "clip": {
                    "x": box["x"],
                    "y": box["y"],
                    "width": width,
                    "height": height,
                    "scale": 1,
                },
                "fromSurface": True,
            },
        )
        data = base64.b64decode(shot.get("data", ""))
        if len(data) > MAX_PNG_BYTES:
            raise RenderTooLarge(
                f"The image is larger than the limit of {MAX_PNG_BYTES // (1024 * 1024)} MB."
            )
        return data, width, height


async def _devtools_port(profile: Path, process: subprocess.Popen[bytes], log: Path) -> int:
    marker = profile / "DevToolsActivePort"
    while True:
        if marker.is_file():
            lines = marker.read_text(encoding="utf-8").splitlines()
            if lines and lines[0].strip().isdigit():
                return int(lines[0])
        status = process.poll()
        if status is not None:
            tail = clean_error(log.read_text(encoding="utf-8", errors="replace")[-_LOG_TAIL:])
            hint = ""
            if "sandbox" in tail.lower():
                hint = (
                    " The browser's sandbox could not start: where a container confines the "
                    "browser, set rendering.sandbox to false."
                )
            raise RenderError(f"The browser exited as it started (status {status}).{hint}")
        await asyncio.sleep(0.05)


async def run_confined(
    settings: RenderSettings,
    work: Callable[[Session], Awaitable[T]],
    *,
    _intercept: bool = True,
) -> T:
    """Start a confined browser, load the render page and run ``work`` on it, all within
    the time limit; the browser is stopped and its folder removed whatever happens.

    ``_intercept`` False (tests only) leaves the requests uninterrupted, to show the
    other layers still refuse them.
    """
    executable = browser.find_browser(settings.browser)
    folder = Path(tempfile.mkdtemp(prefix="spark-render-"))
    process: subprocess.Popen[bytes] | None = None
    devtools: DevTools | None = None
    try:
        async with asyncio.timeout(settings.time_limit):
            profile = folder / "profile"
            profile.mkdir()
            log = folder / "browser.log"
            args = browser.launch_args(executable, profile, sandbox=settings.sandbox)
            process = browser.start(args, folder, log)
            port = await _devtools_port(profile, process, log)
            devtools = await DevTools.connect(port)
            session = Session(devtools, process.pid, intercept=_intercept)
            await session.open()
            return await work(session)
    except TimeoutError as exc:
        raise RenderTimeout(
            f"The render did not finish within {settings.time_limit:g} seconds and was stopped."
        ) from exc
    except (DevToolsError, aiohttp.ClientError, OSError) as exc:
        raise RenderError(f"The browser stopped answering: {clean_error(exc)}") from exc
    finally:
        if devtools is not None:
            try:
                await asyncio.wait_for(devtools.close(), 5)
            except (TimeoutError, aiohttp.ClientError, OSError):
                pass
        if process is not None:
            await asyncio.to_thread(browser.stop, process)
        shutil.rmtree(folder, ignore_errors=True)


async def _render(session: Session, artefact: Chart | Diagram, options: RenderOptions) -> Rendered:
    box = await session.draw(artefact, options)
    data, css_width, css_height = await session.capture(box, options.scale)
    width, height = png_size(data)
    return Rendered(data, width, height, css_width, css_height, pid=session.pid)


def render_png(
    artefact: Chart | Diagram,
    options: RenderOptions | None = None,
    settings: RenderSettings | None = None,
) -> Rendered:
    """Render ``artefact`` to a PNG; raises a :class:`RenderError` with a clear message.

    Synchronous: call it from a worker thread, never on an event loop.
    """
    chosen = options or RenderOptions()
    limits = settings or RenderSettings()
    if not _slots.acquire(timeout=limits.time_limit):
        raise RenderTimeout("Too many renders are running; try again shortly.")
    try:
        return asyncio.run(run_confined(limits, lambda s: _render(s, artefact, chosen)))
    finally:
        _slots.release()


async def render_png_async(
    artefact: Chart | Diagram,
    options: RenderOptions | None = None,
    settings: RenderSettings | None = None,
) -> Rendered:
    """:func:`render_png` on a worker thread, for async callers."""
    return await asyncio.to_thread(render_png, artefact, options, settings)
