"""A prefix cache simulator for measuring prompt caching without a live model.

Each request is mapped to Bedrock Converse parameters by conduit's own mapping
(:func:`conduit.providers.bedrock.mapping.build_converse_request`), so the cache points
counted are the ones Bedrock would receive (at most four, the last kept, none after
Nova's tools). The simulator then plays the provider's cache as Anthropic and Bedrock
document it for Claude: a cache point writes the prefix before it; a later request reads
the longest prefix an earlier request wrote that ends at one of its own cache points or
at a block boundary up to :data:`LOOKBACK` blocks before one, writes up to its own last
cache point, and pays full price for the rest. Tokens are estimated as a quarter of each block's JSON length, the same for every
call, which is enough to compare two request shapes.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from conduit import ModelRequest
from conduit.providers.bedrock.mapping import build_converse_request

#: How many blocks before a cache point the provider checks for an earlier entry.
LOOKBACK = 20

#: A Bedrock model id with prompt caching and a tools cache point.
BEDROCK_MODEL = "anthropic.claude-sonnet-4-6"


@dataclass(frozen=True)
class CallCost:
    """One call's input split as Bedrock reports it."""

    uncached: int
    read: int
    written: int

    @property
    def total(self) -> int:
        return self.uncached + self.read + self.written


def _default(value: Any) -> Any:
    if isinstance(value, bytes):
        return hashlib.sha256(value).hexdigest()
    raise TypeError(type(value).__name__)


def converse_blocks(params: dict[str, Any]) -> list[dict[str, Any]]:
    """The request's blocks in Bedrock's processing order: tools, system, messages."""
    blocks: list[dict[str, Any]] = list(params.get("toolConfig", {}).get("tools", []))
    blocks.extend(params.get("system", []))
    for message in params.get("messages", []):
        for block in message["content"]:
            blocks.append({"role": message["role"], **block})
    return blocks


def cache_points(params: dict[str, Any]) -> int:
    """How many cache points the Converse parameters carry."""
    return sum(1 for b in converse_blocks(params) if "cachePoint" in b)


def bedrock_params(request: ModelRequest, model: str = BEDROCK_MODEL) -> dict[str, Any]:
    return build_converse_request(request.model_copy(update={"model": model}), prompt_caching=True)


def simulate(
    requests: Iterable[ModelRequest], model: str = BEDROCK_MODEL, *, lookback: int = LOOKBACK
) -> list[CallCost]:
    """Each request's uncached, read and written input tokens, in order."""
    written: set[str] = set()
    costs: list[CallCost] = []
    for request in requests:
        blocks = converse_blocks(bedrock_params(request, model))
        digest = hashlib.sha256()
        # (tokens before, prefix key) at every block boundary, and which are cache points
        bounds: list[tuple[int, str]] = [(0, digest.hexdigest())]
        points: list[int] = []  # indexes into bounds
        for block in blocks:
            if "cachePoint" in block:
                points.append(len(bounds) - 1)
                continue
            text = json.dumps(block, sort_keys=True, default=_default)
            digest.update(text.encode("utf-8"))
            bounds.append((bounds[-1][0] + (len(text) + 3) // 4, digest.hexdigest()))
        total = bounds[-1][0]
        read = max(
            (
                bounds[i][0]
                for p in points
                for i in range(max(0, p - lookback), p + 1)
                if bounds[i][1] in written and bounds[i][0] > 0
            ),
            default=0,
        )
        last = max((bounds[p][0] for p in points), default=0)
        costs.append(
            CallCost(uncached=total - max(read, last), read=read, written=max(0, last - read))
        )
        written.update(bounds[p][1] for p in points)
    return costs


def totals(costs: Sequence[CallCost]) -> CallCost:
    return CallCost(
        uncached=sum(c.uncached for c in costs),
        read=sum(c.read for c in costs),
        written=sum(c.written for c in costs),
    )
