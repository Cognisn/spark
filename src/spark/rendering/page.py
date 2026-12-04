"""The page the browser renders on, and the only things it is ever answered.

The page lives at :data:`ORIGIN`, a name that cannot exist on any network
(``.invalid``): the renderer intercepts every request the browser makes and answers
from :func:`asset` or refuses it, so the page and its scripts come from SPARK's own
package and nothing is fetched from anywhere. What it may load is fixed:

* the page itself (:func:`page_html`), with no inline script and a Content Security
  Policy that allows scripts and fonts from :data:`ORIGIN` only, inline styles (Mermaid
  styles its SVG), images from ``data:`` and ``blob:``, and nothing else (no
  connections, frames, workers, objects or forms);
* the bundled ECharts and Mermaid, SPARK's ``diagrams.js`` (the one Mermaid
  configuration SPARK uses: strict security level, HTML labels off) and this package's
  ``render.js``;
* the bundled Inter font, in the weights SPARK's pages use.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Final
from urllib.parse import urlsplit

__all__ = ["ORIGIN", "POLICY", "Asset", "asset", "page_html"]

ORIGIN: Final = "https://render.spark.invalid"

_HERE: Final = Path(__file__).resolve().parent
_STATIC: Final = _HERE.parent / "web" / "static"

# The path the page asks for, and the file that answers it, with its type.
_FILES: Final[dict[str, tuple[Path, str]]] = {
    "/render.js": (_HERE / "render.js", "text/javascript"),
    "/js/diagrams.js": (_STATIC / "js" / "diagrams.js", "text/javascript"),
    "/vendor/echarts.min.js": (
        _STATIC / "vendor" / "echarts" / "echarts.min.js",
        "text/javascript",
    ),
    "/vendor/mermaid.min.js": (
        _STATIC / "vendor" / "mermaid" / "mermaid.min.js",
        "text/javascript",
    ),
    **{
        f"/fonts/inter-latin-{weight}.woff2": (
            _STATIC / "fonts" / f"inter-latin-{weight}.woff2",
            "font/woff2",
        )
        for weight in (400, 500, 600, 700)
    },
}

POLICY: Final = (
    "default-src 'none'; "
    f"script-src {ORIGIN}; "
    "style-src 'unsafe-inline'; "
    "img-src data: blob:; "
    f"font-src {ORIGIN}; "
    "connect-src 'none'; "
    "media-src 'none'; "
    "object-src 'none'; "
    "frame-src 'none'; "
    "child-src 'none'; "
    "worker-src 'none'; "
    "manifest-src 'none'; "
    "form-action 'none'; "
    "base-uri 'none'"
)

_FACES: Final = "\n".join(
    f"@font-face {{ font-family: 'Inter'; font-style: normal; font-weight: {weight}; "
    f"src: url('{ORIGIN}/fonts/inter-latin-{weight}.woff2') format('woff2'); }}"
    for weight in (400, 500, 600, 700)
)


@dataclass(frozen=True)
class Asset:
    """An answer to one request: its body and headers."""

    body: bytes
    headers: tuple[tuple[str, str], ...]


def page_html() -> str:
    """The render page: a stage to draw on, the bundled scripts, no inline script."""
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head><meta charset="utf-8"><title>render</title>\n'
        f"<style>\n{_FACES}\n"
        "html, body { margin: 0; padding: 0; background: transparent; }\n"
        "body { font-family: 'Inter', 'DejaVu Sans', sans-serif; }\n"
        "#stage { position: absolute; left: 0; top: 0; }\n"
        "#scratch { position: absolute; left: 0; top: 0; visibility: hidden; }\n"
        "</style>\n"
        f'<script src="{ORIGIN}/vendor/mermaid.min.js"></script>\n'
        f'<script src="{ORIGIN}/vendor/echarts.min.js"></script>\n'
        f'<script src="{ORIGIN}/js/diagrams.js"></script>\n'
        f'<script src="{ORIGIN}/render.js"></script>\n'
        '</head><body><div id="stage"></div><div id="scratch"></div></body></html>\n'
    )


@cache
def _read(path: Path) -> bytes:
    return path.read_bytes()


def asset(url: str) -> Asset | None:
    """The answer to ``url``, or None when the browser may not have it (refuse it)."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if f"{parts.scheme}://{parts.netloc}" != ORIGIN:
        return None
    path = parts.path or "/"
    if path == "/":
        return Asset(
            page_html().encode("utf-8"),
            (
                ("Content-Type", "text/html; charset=utf-8"),
                ("Content-Security-Policy", POLICY),
                ("Cache-Control", "no-store"),
            ),
        )
    entry = _FILES.get(path)
    if entry is None:
        return None
    file, kind = entry
    return Asset(_read(file), (("Content-Type", kind), ("Cache-Control", "no-store")))
