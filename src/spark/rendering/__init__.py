"""Charts and diagrams rendered to PNG on the server, for documents (SC10, SC12).

The chat page draws charts and Mermaid diagrams in the browser. Documents SPARK writes
(Word and PowerPoint) need them as images, so the server draws them the same way, with
the same bundled scripts and theme, in a confined headless browser:

* :mod:`spark.rendering.render`: :func:`render_png` (and :func:`render_png_async`),
  its options, settings, result and errors.
* :mod:`spark.rendering.browser`: finding the browser, its confined command line,
  starting and stopping it.
* :mod:`spark.rendering.page`: the render page and the only assets it is answered.
* :mod:`spark.rendering.devtools`: the DevTools protocol client.

The container image carries Chromium; personal mode uses an installed Chrome, Chromium
or Edge, or the one ``rendering.browser`` names. See docs/deployment/rendering.md.
"""

from __future__ import annotations

from spark.rendering.browser import find_browser
from spark.rendering.errors import (
    BrowserUnavailable,
    RenderError,
    RenderFailed,
    RenderTimeout,
    RenderTooLarge,
)
from spark.rendering.render import (
    Rendered,
    RenderOptions,
    RenderSettings,
    configure,
    configured_settings,
    render_png,
    render_png_async,
    reset,
    settings_from,
)

__all__ = [
    "BrowserUnavailable",
    "RenderError",
    "RenderFailed",
    "RenderOptions",
    "RenderSettings",
    "RenderTimeout",
    "RenderTooLarge",
    "Rendered",
    "configure",
    "configured_settings",
    "find_browser",
    "render_png",
    "render_png_async",
    "reset",
    "settings_from",
]
