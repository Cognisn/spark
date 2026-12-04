"""What a render can fail with: each a :class:`RenderError` with a clear message.

Messages are written for the person or the model that asked for the render: they say
what went wrong and what to do, and never carry a secret or the browser's own output.
"""

from __future__ import annotations

__all__ = [
    "BrowserUnavailable",
    "RenderError",
    "RenderFailed",
    "RenderTimeout",
    "RenderTooLarge",
]


class RenderError(RuntimeError):
    """A chart or diagram could not be rendered."""


class BrowserUnavailable(RenderError):
    """No browser can be used for rendering; the message says why and what to do."""


class RenderFailed(RenderError):
    """The page could not draw it (for a diagram, Mermaid's message)."""


class RenderTimeout(RenderError):
    """The render did not finish within the time limit; the browser was stopped."""


class RenderTooLarge(RenderError):
    """The image would be larger than the size limit."""
