"""The canned prompt tools: propose one, list them, and read the user's recent prompts
(SC16, SC17).

* ``propose_canned_prompt`` checks a draft (title, instructions, folder) against the
  canned prompt limits and the user's own folders and shows it as a card the user edits,
  then saves or dismisses. It never writes: Save on the card calls the ordinary create
  route as the user. Set ``requested_by_user`` only when the user's own message in this
  turn asks for a canned prompt; SPARK checks that message. Otherwise the proposal is a
  suggestion: allowed once per conversation, and only while the user's "Suggest canned
  prompts" preference is on.
* ``list_canned_prompts`` lists the titles and folders the user can see (System, Mine,
  Shared), so the model can avoid a duplicate or point to an existing prompt.
* ``recent_user_prompts`` gives short excerpts of the messages the user wrote themselves
  in the last days (30 by default, at most 90), for spotting a repeated request. It is
  withheld while suggestions are off.

The tools belong to the ``canned_prompts`` category (``spark.tools.canned_prompts``) and
act for the turn's sender through the bridge the turn carries. Every rule about canned
prompts is the repository's (:mod:`spark.database.canned_prompts`) and every rule about
proposals and the preference is :mod:`spark.canned_prompts.suggestions`'.
"""

from __future__ import annotations

from typing import Any, Final

from spark.canned_prompts import suggestions
from spark.database import canned_prompts as repo

__all__ = ["TOOL_NAMES", "execute", "get_tools"]

TOOL_NAMES: Final = (
    "propose_canned_prompt",
    "list_canned_prompts",
    "recent_user_prompts",
)

_OFF: Final = (
    "Suggestions are off: the user has turned off canned prompt suggestions on the Canned "
    "prompts page. Do not suggest a canned prompt unless they ask for one."
)

_TOOLS: Final[tuple[dict[str, Any], ...]] = (
    {
        "name": "propose_canned_prompt",
        "description": (
            "Propose a canned prompt (a saved, reusable prompt) for the user. SPARK checks "
            "the draft and shows it as a card the user can edit, then Save or Dismiss; "
            "nothing is saved unless they press Save, and you are not told what they chose. "
            "Set requested_by_user to true only when the user's own message asks for a "
            "canned prompt; SPARK checks that message. An unprompted suggestion is allowed "
            "once per conversation and only while the user's suggestions are on."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {
                    "type": "string",
                    "description": "A short, specific title (at most 200 characters).",
                },
                "instructions": {
                    "type": "string",
                    "description": (
                        "The reusable prompt text, written as the user's request to an "
                        "assistant, with no one-off details, secrets or personal data."
                    ),
                },
                "folder": {
                    "type": "string",
                    "description": (
                        "Optional. One of the user's own folders by name or path "
                        "(Work/Reports), or one new folder name for the top level."
                    ),
                },
                "requested_by_user": {
                    "type": "boolean",
                    "description": "True only when the user's message asks for a canned prompt.",
                },
            },
            "required": ["title", "instructions", "requested_by_user"],
        },
    },
    {
        "name": "list_canned_prompts",
        "description": (
            "List the canned prompts the user can see, by title and folder: System, their "
            "own (Mine) and those shared with them, and their own folders. Use it before "
            "proposing one, to avoid a duplicate or to point to an existing prompt."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "recent_user_prompts",
        "description": (
            "Short excerpts of the messages the user wrote themselves in their "
            "conversations over the last days, newest first, to notice a request they "
            "keep repeating. Never the assistant's messages or other people's. Withheld "
            "when the user has turned canned prompt suggestions off."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "days": {
                    "type": "integer",
                    "description": "How many days back (default 30, at most 90).",
                },
                "limit": {
                    "type": "integer",
                    "description": "How many excerpts at most (default 50, at most 100).",
                },
            },
        },
    },
)


class _Refused(Exception):
    pass


def get_tools() -> list[dict[str, Any]]:
    """The tool definitions."""
    return [dict(tool) for tool in _TOOLS]


def _server() -> bool:
    from spark import mode

    try:
        return mode.is_server()
    except RuntimeError:
        return False


def _user(config: dict[str, Any]) -> tuple[str, Any]:
    """The turn's sender and the bridge, or a refusal."""
    user = config.get("_kg_user_guid") or config.get("_user_guid")
    db = config.get("_kg_db")
    if not user or db is None:
        raise _Refused("The canned prompt tools work only for a signed-in user's conversation.")
    return str(user), db


def _conversation(config: dict[str, Any]) -> int:
    cid = config.get("_kg_conversation_id")
    if not cid:
        raise _Refused("propose_canned_prompt works only in a conversation.")
    return int(cid)


def _suggestions_on(db: Any, user: str) -> bool:
    on: bool = db.call(suggestions.suggestions_on, user, server=_server())
    return on


def _propose(config: dict[str, Any], args: dict[str, Any]) -> str:
    from spark.projects.cards import turn_message

    user, db = _user(config)
    cid = _conversation(config)
    if args.get("requested_by_user") is True:
        message = db.call(turn_message, user, cid)
        if not suggestions.asks_for_canned_prompt(message):
            raise _Refused(
                "Nothing was proposed: the user's message in this turn did not ask for a "
                "canned prompt. To suggest one unprompted, set requested_by_user to false."
            )
    else:
        if not _suggestions_on(db, user):
            raise _Refused(_OFF)
        shown = db.call(repo.proposals_in, user, cid, suggestions.PROPOSAL_MARKER)
        if shown:
            raise _Refused(
                "Nothing was proposed: a canned prompt has already been proposed in this "
                "conversation. Do not suggest another one here."
            )
    try:
        draft = db.call(
            suggestions.proposal,
            user,
            args.get("title"),
            args.get("instructions"),
            args.get("folder"),
        )
    except suggestions.ProposalRefused as refused:
        raise _Refused(f"Nothing was proposed: {refused}") from refused
    if draft.new_folder:
        where = f'a new folder "{draft.new_folder}"'
    elif draft.folder:
        where = f'the folder "{draft.folder}"'
    else:
        where = "the top level of My Canned Prompts"
    return (
        f"{draft.line()}\n"
        f'The user sees a card proposing the canned prompt "{draft.title}" in {where}, '
        "which they can edit, then Save or Dismiss. Nothing has been saved, and you will "
        "not be told what they chose: do not say it was saved. Unless they asked for it, "
        "do not suggest another canned prompt in this conversation."
    )


def _list(config: dict[str, Any], _args: dict[str, Any]) -> str:
    user, db = _user(config)
    seen = db.call(repo.visible, user)
    system_paths = suggestions.folder_paths(seen.system_folders)
    paths = suggestions.folder_paths(seen.folders)

    def entry(prompt: dict[str, Any], where: dict[int, str]) -> str:
        folder = prompt["folder_id"]
        place = f" (folder: {where[folder]})" if folder is not None and folder in where else ""
        return f'- {prompt["id"]}: "{prompt["title"]}"{place}'

    def by_title(prompts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return sorted(prompts, key=lambda p: (str(p["title"]).casefold(), p["id"]))

    lines = ["Canned prompts the user can see (id: title):", "", "System:"]
    lines += [entry(p, system_paths) for p in by_title(seen.system_prompts)] or ["- none"]
    lines += ["", "Mine:"]
    lines += [entry(p, paths) for p in by_title(seen.prompts)] or ["- none"]
    lines += [
        "",
        "My folders: " + (", ".join(sorted(paths.values(), key=str.casefold)) or "none"),
    ]
    if _server():
        lines += ["", "Shared with the user:"]
        lines += [entry(p, {}) for p in by_title(seen.shared)] or ["- none"]
    if not _suggestions_on(db, user):
        lines += ["", _OFF]
    return "\n".join(lines)


def _recent(config: dict[str, Any], args: dict[str, Any]) -> str:
    user, db = _user(config)
    if not _suggestions_on(db, user):
        raise _Refused(_OFF)
    try:
        days, found = db.call(
            suggestions.recent_prompts,
            user,
            days=args.get("days"),
            limit=args.get("limit"),
        )
    except suggestions.ProposalRefused as refused:
        raise _Refused(f"days and limit: {refused}") from refused
    if not found:
        return f"The user wrote no messages in the last {days} days."
    lines = [
        f"The user's own messages in the last {days} days, newest first "
        f"({len(found)}, each cut to {suggestions.EXCERPT_MAX} characters):"
    ]
    lines += [f"- {e.sent}, conversation {e.conversation_id}: {e.text}" for e in found]
    return "\n".join(lines)


_RUN: Final = {
    "propose_canned_prompt": _propose,
    "list_canned_prompts": _list,
    "recent_user_prompts": _recent,
}


def execute(tool_name: str, tool_input: dict[str, Any], config: dict[str, Any]) -> tuple[str, bool]:
    """Run a canned prompt tool for the turn's sender; returns (text, is_error)."""
    try:
        return _RUN[tool_name](config, dict(tool_input or {})), False
    except _Refused as refused:
        return str(refused), True
