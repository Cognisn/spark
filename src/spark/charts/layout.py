"""A user's saved layout of a network chart (CL1 to CL3).

A network chart is a chart whose option has a ``graph`` series with the ``force``
layout (``create_chart`` with type ``graph``). On such a chart the user may lock the
nodes (the force simulation stops and every node stays where it is) and drag nodes to
new places; the lock and the positions are kept per user and per chart
(:mod:`spark.database.chart_layouts`) and applied whenever the chart is drawn again.

A layout is ``{"locked": bool, "positions": {node name: [x, y]}}``. Positions are
normalised to the arrangement's own bounding square (each coordinate from 0 to 1), so
a small card and the larger preview pane draw the same arrangement. Node names are the
option's ``name`` of each node (unique in a chart). Nothing else is accepted: no more
positions than a chart may have nodes, names no longer than a chart label, finite
coordinates in range, and a body no larger than :data:`MAX_BODY_BYTES`.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from spark.charts.schema import LIMITS

__all__ = [
    "MAX_BODY_BYTES",
    "MAX_NODES",
    "Layout",
    "LayoutRefused",
    "graph_nodes",
    "parse_layout",
]

#: At most one position for each node a chart may have.
MAX_NODES: Final = LIMITS.nodes
#: The largest request body a layout may arrive in (200 positions with long names fit).
MAX_BODY_BYTES: Final = 64 * 1024

_KEYS: Final = frozenset({"locked", "positions"})


class LayoutRefused(ValueError):
    """A layout that is not one SPARK keeps; the message says what is wrong."""


@dataclass(frozen=True)
class Layout:
    """One user's arrangement of one chart."""

    locked: bool
    positions: dict[str, tuple[float, float]] = field(default_factory=dict)

    def keeping(self, names: Iterable[str]) -> Layout:
        """The layout with only the positions of ``names`` (the chart's own nodes)."""
        wanted = set(names)
        return Layout(self.locked, {n: p for n, p in self.positions.items() if n in wanted})

    def as_json(self) -> dict[str, Any]:
        """The layout as the page reads it."""
        return {
            "locked": self.locked,
            "positions": {name: [x, y] for name, (x, y) in self.positions.items()},
        }


def graph_nodes(option: Mapping[str, Any]) -> list[str] | None:
    """The node names of a chart's force-layout graph series, or None when the chart has
    no such series (no layout to keep)."""
    series = option.get("series")
    if not isinstance(series, list):
        return None
    for item in series:
        if (
            isinstance(item, Mapping)
            and item.get("type") == "graph"
            and item.get("layout") == "force"
        ):
            data = item.get("data")
            if not isinstance(data, list):
                return []
            return [
                str(node["name"])
                for node in data
                if isinstance(node, Mapping) and isinstance(node.get("name"), str)
            ]
    return None


def _coordinate(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LayoutRefused(f"The position of {name!r} must be two numbers.")
    number = float(value)
    if not math.isfinite(number) or not 0.0 <= number <= 1.0:
        raise LayoutRefused(f"The position of {name!r} must be between 0 and 1.")
    return number


def parse_layout(body: Any) -> Layout:
    """Check a layout the page sent; raises :class:`LayoutRefused`."""
    if not isinstance(body, Mapping):
        raise LayoutRefused("A layout must be a JSON object.")
    unknown = set(body) - _KEYS
    if unknown:
        raise LayoutRefused(f"Unknown fields: {', '.join(sorted(map(str, unknown)))}.")
    locked = body.get("locked")
    if not isinstance(locked, bool):
        raise LayoutRefused("locked must be true or false.")
    raw = body.get("positions", {})
    if not isinstance(raw, Mapping):
        raise LayoutRefused("positions must map node names to [x, y].")
    if len(raw) > MAX_NODES:
        raise LayoutRefused(f"A layout holds at most {MAX_NODES} nodes.")
    positions: dict[str, tuple[float, float]] = {}
    for name, point in raw.items():
        if not isinstance(name, str) or not name or len(name) > LIMITS.label:
            raise LayoutRefused(f"A node name must be 1 to {LIMITS.label} characters.")
        if not isinstance(point, list) or len(point) != 2:
            raise LayoutRefused(f"The position of {name!r} must be two numbers.")
        positions[name] = (_coordinate(point[0], name), _coordinate(point[1], name))
    return Layout(locked, positions)
