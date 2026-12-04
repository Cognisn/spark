"""Canned prompts the model proposes, and the user's own recent prompts (SC16, SC17).

The model never saves a canned prompt. ``propose_canned_prompt`` checks a draft against
the canned prompt limits and the user's own folders (:func:`proposal`) and answers with
a card line (:data:`PROPOSAL_MARKER`); the chat page shows the draft as an editable card
whose Save calls the ordinary create route as the user, and whose Dismiss records
nothing. Unprompted proposals are allowed once per conversation, and only while the
user's preference :data:`SUGGEST_KEY` is on (it is by default); a proposal the user
asked for in their own message (:func:`asks_for_canned_prompt`) is always allowed.

:func:`recent_prompts` gives short excerpts of the messages the user wrote themselves in
the last days, for spotting a request they keep repeating: never the model's messages,
another member's, or tool results stored in the user's place.

The preference is kept like every other user preference: ``user_preferences`` on a
server, ``config.yaml`` in personal mode (:mod:`spark.instance_settings`).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from spark.database import canned_prompts as repo
from spark.db.engine import Executor

__all__ = [
    "DAYS_DEFAULT",
    "DAYS_MAX",
    "EXCERPT_MAX",
    "LIMIT_DEFAULT",
    "LIMIT_MAX",
    "PROPOSAL_MARKER",
    "SUGGEST_DEFAULT",
    "SUGGEST_KEY",
    "Excerpt",
    "Proposal",
    "ProposalRefused",
    "asks_for_canned_prompt",
    "excerpt",
    "folder_paths",
    "is_user_text",
    "proposal",
    "recent_prompts",
    "set_suggestions",
    "suggestions_on",
]

#: The user preference that turns the model's unprompted suggestions on or off.
SUGGEST_KEY: Final = "canned_prompts.suggest"
#: Its value until the user changes it.
SUGGEST_DEFAULT: Final = True

#: Begins the line of a tool result that carries a proposal (JSON after it).
PROPOSAL_MARKER: Final = "[spark-canned-prompt]"

#: recent_user_prompts: how far back by default, at most, and how many excerpts.
DAYS_DEFAULT: Final = 30
DAYS_MAX: Final = 90
LIMIT_DEFAULT: Final = 50
LIMIT_MAX: Final = 100
#: The longest excerpt, in characters (an ellipsis marks a cut).
EXCERPT_MAX: Final = 200

# Messages SPARK writes in the user's place: never the user's own words.
_SPARK_MARKERS: Final = (
    "[TURN CANCELLED",
    "[COMPACTED CONTEXT",
    "[EMERGENCY TRUNCATION",
)

# A request for a canned prompt in the user's own words: "canned prompt", "saved
# prompt", "reusable prompt" or "prompt template", or "save this as a prompt".
_REQUEST: Final = re.compile(
    r"\b(?:canned|saved|reusable|stock)\s+prompts?\b"
    r"|\bprompt\s+templates?\b"
    r"|\bsave\b[^.!?\n]{0,60}?\bas\s+(?:a\s+|my\s+|an?\s+new\s+)?prompts?\b",
    re.IGNORECASE,
)


class ProposalRefused(ValueError):
    """A draft that cannot be offered (the message says why; nothing is shown)."""


@dataclass(frozen=True, slots=True)
class Proposal:
    """A checked draft: what the card shows. ``folder_id`` is one of the user's own
    folders; ``new_folder`` names a top-level folder the card offers to create."""

    title: str
    instructions: str
    folder_id: int | None
    folder: str | None
    new_folder: str | None

    def line(self) -> str:
        """The card line: the folder only (the title and instructions are the call's
        own input, which the page already has; the line must stay short)."""
        data = {
            "folder_id": self.folder_id,
            "folder": self.folder,
            "new_folder": self.new_folder,
        }
        return f"{PROPOSAL_MARKER} {json.dumps(data, separators=(',', ':'))}"


@dataclass(frozen=True, slots=True)
class Excerpt:
    """One of the user's own messages, cut short."""

    conversation_id: int
    sent: str
    text: str


def asks_for_canned_prompt(text: str | None) -> bool:
    """Whether a message, in the user's own words, asks for a canned prompt."""
    return bool(text) and _REQUEST.search(str(text)) is not None


# -- The preference ---------------------------------------------------------------------


async def suggestions_on(db: Executor, user_guid: str, *, server: bool) -> bool:
    """Whether ``user_guid`` lets the model suggest canned prompts unprompted.

    A server reads the user's row in ``user_preferences``; personal mode reads
    ``config.yaml`` through the settings accessor (its default when none is configured).
    """
    if server:
        from spark.instance_settings import repository

        stored = await repository.load_preferences(db, user_guid)
        return bool(stored.get(SUGGEST_KEY, SUGGEST_DEFAULT))
    from spark.instance_settings import accessor

    try:
        return bool(accessor.get(SUGGEST_KEY))
    except RuntimeError:
        return SUGGEST_DEFAULT


async def set_suggestions(db: Executor, user_guid: str, on: bool) -> bool:
    """Server mode: store the preference for ``user_guid`` (audited as a setting change)."""
    from spark.instance_settings import accessor

    return bool(await accessor.set_preference(db, user_guid, SUGGEST_KEY, bool(on)))


# -- Proposals --------------------------------------------------------------------------


def folder_paths(folders: Sequence[Mapping[str, Any]]) -> dict[int, str]:
    """Each folder's path ("Work/Reports") from its parents, by id."""
    by_id = {int(f["id"]): f for f in folders}
    paths: dict[int, str] = {}
    for fid in by_id:
        names: list[str] = []
        seen: set[int] = set()
        current: int | None = fid
        while current is not None and current in by_id and current not in seen:
            seen.add(current)
            names.append(str(by_id[current]["name"]))
            parent = by_id[current]["parent_id"]
            current = int(parent) if parent is not None else None
        paths[fid] = "/".join(reversed(names))
    return paths


def _clean_title(value: Any) -> str:
    title = str(value or "").strip()
    if not title:
        raise ProposalRefused("Give the canned prompt a title.")
    if len(title) > repo.TITLE_MAX:
        raise ProposalRefused(f"A title is at most {repo.TITLE_MAX} characters.")
    return title


def _clean_instructions(value: Any) -> str:
    text = str(value or "")
    if not text.strip():
        raise ProposalRefused("Write the canned prompt's instructions.")
    if len(text) > repo.INSTRUCTIONS_MAX:
        raise ProposalRefused(f"Instructions are at most {repo.INSTRUCTIONS_MAX:,} characters.")
    return text


async def proposal(
    db: Executor, user_guid: str, title: Any, instructions: Any, folder: Any = None
) -> Proposal:
    """Check a draft for ``user_guid`` and place it; writes nothing.

    ``folder`` names one of the user's own folders by name or path ("Work/Reports"),
    ignoring case; a name that matches none of them is offered as a new top-level folder.
    """
    clean_title = _clean_title(title)
    text = _clean_instructions(instructions)
    wanted = str(folder or "").strip().strip("/").strip()
    if not wanted:
        return Proposal(clean_title, text, None, None, None)
    seen = await repo.visible(db, user_guid)
    paths = folder_paths(seen.folders)
    key = "/".join(part.strip() for part in wanted.split("/")).casefold()
    by_path = [fid for fid, path in paths.items() if path.casefold() == key]
    by_name = [f["id"] for f in seen.folders if str(f["name"]).casefold() == key]
    match = by_path or by_name
    if match:
        fid = int(sorted(match)[0])
        return Proposal(clean_title, text, fid, paths[fid], None)
    if "/" in wanted:
        raise ProposalRefused(
            "That folder path is not one of the user's folders: give an existing folder, "
            "or one new folder name for the top level."
        )
    if len(wanted) > repo.FOLDER_NAME_MAX:
        raise ProposalRefused(f"A folder name is at most {repo.FOLDER_NAME_MAX} characters.")
    return Proposal(clean_title, text, None, None, wanted)


# -- The user's own recent prompts ------------------------------------------------------


def is_user_text(content: str) -> bool:
    """Whether a stored ``user`` message is words the user typed: not tool results, not
    a SPARK marker, not a list of content blocks."""
    text = content.lstrip()
    if not text or text.startswith(repo.TOOL_RESULTS_PREFIX) or text.startswith(_SPARK_MARKERS):
        return False
    if text.startswith("["):
        try:
            blocks = json.loads(text)
        except ValueError:
            return True
        return not (isinstance(blocks, list) and all(isinstance(b, dict) for b in blocks))
    return True


def excerpt(content: str) -> str:
    """A message cut to :data:`EXCERPT_MAX` characters on one line, its attachment note
    left out."""
    from spark.tools.my_files import split_note

    text, _files = split_note(content)
    flat = " ".join(text.split())
    if len(flat) <= EXCERPT_MAX:
        return flat
    return flat[: EXCERPT_MAX - 1].rstrip() + "…"


def _bounded(value: Any, default: int, maximum: int) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise ProposalRefused("Give a whole number.")
    try:
        number = int(value)
    except (TypeError, ValueError) as bad:
        raise ProposalRefused("Give a whole number.") from bad
    if number < 1:
        raise ProposalRefused("Give a whole number of at least 1.")
    return min(number, maximum)


async def recent_prompts(
    db: Executor,
    user_guid: str,
    *,
    days: Any = None,
    limit: Any = None,
    now: datetime | None = None,
) -> tuple[int, list[Excerpt]]:
    """The window used (days) and up to ``limit`` excerpts of ``user_guid``'s own
    messages in it, newest first."""
    window = _bounded(days, DAYS_DEFAULT, DAYS_MAX)
    count = _bounded(limit, LIMIT_DEFAULT, LIMIT_MAX)
    since = ((now or datetime.now(UTC)) - timedelta(days=window)).isoformat()
    # Tool results share the role: read more rows than wanted, then keep the user's words.
    rows = await repo.recent_user_messages(db, user_guid, since, count * 4)
    found: list[Excerpt] = []
    for row in rows:
        if not is_user_text(row["content"]):
            continue
        text = excerpt(row["content"])
        if not text:
            continue
        found.append(Excerpt(row["conversation_id"], row["timestamp"][:10], text))
        if len(found) >= count:
            break
    return window, found
