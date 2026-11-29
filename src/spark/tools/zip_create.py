"""create_zip: a ZIP archive SPARK builds from files, links, web addresses and text.

The model passes a title, an optional file name and a list of entries. Each entry is a
path inside the archive (sub-folders with ``/``) and one source:

* ``file_id``: one of the sender's own files, a file of this conversation (any
  member's), or a resource the conversation inherits from its project, exactly as
  ``read_my_file`` and ``show_document`` reach them. Another person's file elsewhere is
  left out as a file that does not exist.
* ``link``: a document link one of the sender's MCP servers returned, fetched under the
  preview's fetch guard (:mod:`spark.preview.guard`), as ``show_document`` fetches it.
* ``url``: a public web address, fetched under the same guard with an origin made for
  its own host and no private address (:func:`web_origin`), so a private, loopback or
  link-local address, credentials in the address and a redirect to another host are all
  refused. A ``url`` also needs the web tools for the sender (the tool decision point,
  :func:`spark.tools.registry.is_category_available`).
* ``text``: UTF-8 text the model writes.

An entry whose path ends in ``/`` and has no source is an empty folder.

Every path is made safe before anything is fetched or written (:func:`safe_entry_path`):
a path problem, a duplicate, a file and a folder of the same name, or too many entries
refuses the whole archive. A source that fails when it is read (not found, refused by
the guard, too large, out of time) is left out, and the answer says which and why; when
no file is left, no archive is made. Each entry and the total of all of them are held to
the attachment limit, and every fetch to :data:`FETCH_TIMEOUT` seconds within
:data:`FETCH_BUDGET` seconds for the whole archive.

The archive is built in the scope's staging directory, then kept in the sender's file
area through :meth:`~spark.files.scope.ToolScope.write_artefact` as a file of the
conversation (kind ``archive``, ``application/zip``, under the quota). The answer names
the archive, its file id and each entry with its size, then carries the document card
line (:data:`spark.preview.service.CARD_MARKER`), which the chat page shows as a card
with a download. Content is never logged.

The tool belongs to the archives category and is turned on by
``embedded_tools.archives.create`` (default on).
"""

from __future__ import annotations

import shutil
import time
import unicodedata
import uuid
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, Final
from urllib.parse import urlsplit

from spark import files as files_pkg
from spark.database import files as files_db
from spark.db.engine import Row
from spark.files.area import BridgeLike, FileArea
from spark.files.scope import ToolScope, ToolScopeUnavailable
from spark.files.titles import TitleRefused, require_title
from spark.preview import guard, sources
from spark.preview.guard import Fetched, LinkRefused, McpOrigin, Resolver
from spark.preview.kinds import Kind
from spark.preview.service import Card, card_line, safe_name

__all__ = [
    "FETCH_BUDGET",
    "FETCH_TIMEOUT",
    "MAX_ENTRIES",
    "MAX_PATH_CHARS",
    "TOOL_NAME",
    "ZIP_MIME",
    "ZipRefused",
    "execute",
    "fetch_web",
    "get_tools",
    "safe_entry_path",
    "web_origin",
]

TOOL_NAME: Final = "create_zip"
ZIP_MIME: Final = "application/zip"
MAX_ENTRIES: Final = 100
MAX_PATH_CHARS: Final = 240
FETCH_TIMEOUT: Final = guard.DEFAULT_TIMEOUT
FETCH_BUDGET: Final = 120.0
# Used for the size limits only when the administrator set no attachment limit.
NO_LIMIT_CEILING: Final = 1024 * 1024 * 1024
_SOURCES: Final = ("file_id", "link", "url", "text")
_PORTS: Final = {"http": 80, "https": 443}
_CHUNK: Final = 1024 * 1024

# How links and web addresses are fetched, and where links may come from; tests put
# stubs here, so no test makes a live call.
FetchLink = Callable[..., Fetched]
fetch_link: FetchLink = guard.fetch
link_origins: Callable[[Any], list[McpOrigin]] = sources.origins_for


def _now() -> float:
    return time.monotonic()


_TOOL: Final[dict[str, Any]] = {
    "name": TOOL_NAME,
    "description": (
        "Create a ZIP archive for the user to download, with sub-folders, from their files, "
        "document links their MCP servers returned, public web addresses, and text you "
        "write. Each entry is a path inside the archive (folders with '/', for example "
        "'reports/2026/summary.md') and one source: file_id (one of the user's files, a "
        "file of this conversation or a project resource, from list_my_files), link (a "
        "document link an MCP server returned), url (a public web page or file) or text. "
        "A path ending in '/' with no source is an empty folder. The archive is kept in "
        "the user's files and offered for download in the conversation. Use "
        "get_tool_documentation('create_zip') for the limits."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "title": {
                "type": "string",
                "description": (
                    "Required. A short, specific title for the archive, such as 'Supplier "
                    "research pack' (no file extension). It names the archive in the "
                    "conversation."
                ),
            },
            "name": {
                "type": "string",
                "description": "The archive's file name. Default: the title, with .zip.",
            },
            "entries": {
                "type": "array",
                "description": f"The archive's entries, 1 to {MAX_ENTRIES}.",
                "items": {
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": (
                                "The path inside the archive, relative, with '/' between "
                                "folders. End it with '/' for an empty folder."
                            ),
                        },
                        "file_id": {
                            "type": "integer",
                            "description": "A file id from list_my_files.",
                        },
                        "link": {
                            "type": "string",
                            "description": "A document link one of the MCP servers returned.",
                        },
                        "url": {
                            "type": "string",
                            "description": "A public web address (http or https).",
                        },
                        "text": {
                            "type": "string",
                            "description": "Text to store as the file, in UTF-8.",
                        },
                    },
                    "required": ["path"],
                },
            },
        },
        "required": ["title", "entries"],
    },
}


def get_tools() -> list[dict[str, Any]]:
    """The tool definition."""
    return [dict(_TOOL)]


class ZipRefused(Exception):
    """The archive cannot be made as asked; the message says what to change."""


class _LeftOut(Exception):
    """One source could not be read; the message says why, plainly."""


@dataclass(frozen=True)
class _Entry:
    path: str
    is_dir: bool
    source: str | None = None
    value: Any = None


# -- Entry paths --------------------------------------------------------------------------


def _has_control(text: str) -> bool:
    return any(unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp") for ch in text)


def safe_entry_path(raw: Any) -> tuple[str, bool]:
    """``raw`` as a safe path inside the archive, and whether it is a folder.

    Relative only, ``/`` between parts, no ``.`` or ``..`` or empty parts, no drive
    letter, colon or backslash, no control or format characters, no part that starts or
    ends with a space or ends with a dot, at most :data:`MAX_PATH_CHARS` characters.
    Raises :class:`ZipRefused`.
    """
    if not isinstance(raw, str) or raw == "":
        raise ZipRefused("every entry needs a path inside the archive.")
    shown = repr(raw[:60])
    if len(raw) > MAX_PATH_CHARS:
        raise ZipRefused(f"the path {shown}... is longer than {MAX_PATH_CHARS} characters.")
    if _has_control(raw):
        raise ZipRefused(f"the path {shown} has a control character in it.")
    if "\\" in raw:
        raise ZipRefused(f"the path {shown} uses a backslash; use '/' between folders.")
    if ":" in raw:
        raise ZipRefused(f"the path {shown} has a colon or drive letter in it.")
    if raw.startswith("/"):
        raise ZipRefused(f"the path {shown} starts with '/'; give a relative path.")
    is_dir = raw.endswith("/")
    body = raw[:-1] if is_dir else raw
    for part in body.split("/"):
        if part in ("", ".", ".."):
            raise ZipRefused(f"the path {shown} has an empty, '.' or '..' part.")
        if part != part.strip() or part.endswith("."):
            raise ZipRefused(
                f"the path {shown} has a name that starts or ends with a space or ends "
                "with a dot."
            )
    return raw, is_dir


def _file_id(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _entry(raw: Any) -> _Entry:
    if not isinstance(raw, dict):
        raise ZipRefused("each entry is an object with a path and one source.")
    path, is_dir = safe_entry_path(raw.get("path"))
    given = [key for key in _SOURCES if raw.get(key) is not None]
    if is_dir:
        if given:
            raise ZipRefused(f"the folder {path!r} ends with '/', so it takes no source.")
        return _Entry(path, True)
    if len(given) != 1:
        raise ZipRefused(
            f"the entry {path!r} needs exactly one source: file_id, link, url or text."
        )
    source = given[0]
    value = raw[source]
    if source == "file_id":
        value = _file_id(value)
        if value is None:
            raise ZipRefused(f"the entry {path!r} has a file_id that is not a file id.")
    elif not isinstance(value, str):
        raise ZipRefused(f"the entry {path!r} has a {source} that is not text.")
    return _Entry(path, False, source, value)


def plan_entries(raw: Any) -> list[_Entry]:
    """Every entry checked, before anything is fetched; raises :class:`ZipRefused`."""
    if not isinstance(raw, list) or not raw:
        raise ZipRefused("entries must be a list of at least one entry.")
    if len(raw) > MAX_ENTRIES:
        raise ZipRefused(f"an archive has at most {MAX_ENTRIES} entries; {len(raw)} were given.")
    entries = [_entry(item) for item in raw]
    seen: set[str] = set()
    files: set[str] = set()
    folders: set[str] = set()
    for entry in entries:
        key = entry.path.rstrip("/").casefold()
        if key in seen:
            raise ZipRefused(f"the path {entry.path!r} is given more than once.")
        seen.add(key)
        parts = key.split("/")
        folders.update("/".join(parts[:n]) for n in range(1, len(parts)))
        (folders if entry.is_dir else files).add(key)
    clash = files & folders
    if clash:
        raise ZipRefused(
            f"{sorted(clash)[0]!r} is both a file and a folder; give them different names."
        )
    return entries


# -- Web addresses ------------------------------------------------------------------------


def web_origin(url: str) -> McpOrigin:
    """The guard origin for a public web address: its own host, no private address.

    Raises :class:`~spark.preview.guard.LinkRefused` for anything but http or https, an
    address with a user name or password, or one with no usable host or port.
    """
    parts = urlsplit(str(url).strip())
    scheme = parts.scheme.lower()
    if scheme not in _PORTS:
        raise LinkRefused("Only http and https web addresses can be fetched.")
    if parts.username is not None or parts.password is not None:
        raise LinkRefused("Web addresses that carry a user name or password are not fetched.")
    host = (parts.hostname or "").strip().rstrip(".").lower()
    try:
        port = parts.port or _PORTS[scheme]
    except ValueError as exc:
        raise LinkRefused("The web address has no usable port.") from exc
    if not host:
        raise LinkRefused("The web address has no usable host.")
    return McpOrigin(name="web", scheme=scheme, host=host, port=int(port))


def fetch_web(
    url: str,
    *,
    max_bytes: int | None,
    timeout: float,
    fetcher: FetchLink | None = None,
    resolver: Resolver | None = None,
) -> Fetched:
    """Fetch a public web address under the fetch guard; raises ``LinkRefused``."""
    fetch = fetcher if fetcher is not None else fetch_link
    extra: dict[str, Any] = {} if resolver is None else {"resolver": resolver}
    return fetch(url, [web_origin(url)], max_bytes=max_bytes, timeout=timeout, **extra)


# -- Reading the sources ------------------------------------------------------------------


class _Reader:
    """Reads each entry's source for the turn's sender only."""

    def __init__(
        self,
        db: BridgeLike,
        area: FileArea,
        user: str,
        conversation_id: int | None,
        permissions: Any,
        limit: int,
    ) -> None:
        self.db = db
        self.area = area
        self.user = user
        self.conversation_id = conversation_id
        self.permissions = permissions
        self.limit = limit
        self.started: float | None = None
        self._origins: list[McpOrigin] | None = None

    def read(self, entry: _Entry) -> bytes:
        if entry.source == "text":
            data = str(entry.value).encode("utf-8")
        elif entry.source == "file_id":
            data = self._file(int(entry.value))
        elif entry.source == "link":
            data = self._fetch(str(entry.value), web=False)
        else:
            data = self._fetch(str(entry.value), web=True)
        if len(data) > self.limit:
            raise _LeftOut(f"it is larger than the limit of {self.limit:,} bytes.")
        return data

    def _row(self, file_id: int) -> tuple[Row, str] | None:
        row: Row | None = self.db.call(files_db.get_user_file, self.user, file_id)
        if row is not None:
            return row, self.user
        if self.conversation_id is None:
            return None
        row = self.db.call(files_db.get_conversation_file, self.user, self.conversation_id, file_id)
        if row is not None:
            return row, str(row["user_guid"])
        from spark.database import projects as projects_db

        found: Row | None = self.db.call(
            projects_db.resource_for_conversation, self.user, self.conversation_id, file_id
        )
        if found is None:
            return None
        return found, str(found["owner_guid"])

    def _file(self, file_id: int) -> bytes:
        missing = _LeftOut(f"file {file_id} is not one of your files or this conversation's files.")
        found = self._row(file_id)
        if found is None:
            raise missing
        row, owner = found
        try:
            with self.area.store.open(owner, str(row["storage_key"])) as handle:
                data: bytes = handle.read(self.limit + 1)
        except (FileNotFoundError, OSError) as exc:
            raise missing from exc
        return data

    def _fetch(self, url: str, *, web: bool) -> bytes:
        if web:
            from spark.tools.registry import is_category_available

            if not is_category_available("web", permissions=self.permissions):
                raise _LeftOut("your role does not allow the web tools.")
        now = _now()
        if self.started is None:
            self.started = now
        left = FETCH_BUDGET - (now - self.started)
        if left <= 0:
            raise _LeftOut("the time for fetching ran out.")
        timeout = min(FETCH_TIMEOUT, left)
        try:
            if web:
                fetched = fetch_web(url, max_bytes=self.limit, timeout=timeout)
            else:
                if self._origins is None:
                    self._origins = link_origins(self.permissions)
                fetched = fetch_link(url, self._origins, max_bytes=self.limit, timeout=timeout)
        except LinkRefused as refused:
            raise _LeftOut(str(refused)) from refused
        except Exception as exc:  # noqa: BLE001 - one failed source never stops the archive
            raise _LeftOut("it could not be fetched.") from exc
        return fetched.content


# -- Building and keeping the archive -----------------------------------------------------


def _write_zip(target: Path, included: Sequence[tuple[_Entry, bytes | None]]) -> None:
    stamp = time.localtime()[:6]
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for entry, data in included:
            info = zipfile.ZipInfo(entry.path, date_time=stamp)
            if entry.is_dir:
                info.external_attr = (0o40755 << 16) | 0x10
                zf.writestr(info, b"")
            else:
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o644 << 16
                zf.writestr(info, data or b"")


def _copy(staged: Path, target: Path) -> None:
    with staged.open("rb") as src, target.open("wb") as out:
        shutil.copyfileobj(src, out, _CHUNK)


def _archive_name(name: Any, title: str) -> str:
    chosen = safe_name(name if isinstance(name, str) and name.strip() else title)
    return chosen if chosen.lower().endswith(".zip") else f"{chosen}.zip"


def _turn(config: dict[str, Any]) -> tuple[str, BridgeLike, int | None]:
    user = config.get("_user_guid") or config.get("_kg_user_guid")
    db = config.get("_files_db") or config.get("_kg_db")
    if not user or db is None:
        raise ToolScopeUnavailable("create_zip needs a signed-in user's file area.")
    cid = config.get("_kg_conversation_id")
    return str(user), db, int(cid) if cid else None


def _answer(
    card: Card,
    included: Sequence[tuple[_Entry, bytes | None]],
    left_out: Sequence[tuple[str, str]],
) -> str:
    lines = [
        f'Archive "{card.title}" created as {card.name} ({card.size:,} bytes), file '
        f"{card.file_id}, kept in the user's files and offered for download, with "
        f"{len(included)} entries:"
    ]
    for entry, data in included:
        size = "folder" if entry.is_dir else f"{len(data or b''):,} bytes"
        lines.append(f"- {entry.path} ({size})")
    lines.extend(_left_out_lines(left_out))
    if card.conversation_id:
        lines.append(card_line(card))
    return "\n".join(lines)


def _left_out_lines(left_out: Sequence[tuple[str, str]]) -> list[str]:
    if not left_out:
        return []
    return ["Left out:", *(f"- {path}: {reason}" for path, reason in left_out)]


def execute(tool_input: dict[str, Any], config: dict[str, Any]) -> tuple[str, bool]:
    """Build and keep the archive for the turn's sender; returns (text, is_error).

    Raises :class:`~spark.files.scope.ToolScopeUnavailable` without a user or a bridge
    and :class:`~spark.files.area.FileAreaNotConfigured` without storage.
    """
    from spark.tools.registry import tool_permissions

    user, db, conversation_id = _turn(config)
    try:
        title = require_title(tool_input.get("title"))
        entries = plan_entries(tool_input.get("entries"))
    except (TitleRefused, ZipRefused) as refused:
        return f"The archive was not made: {refused}", True
    name = _archive_name(tool_input.get("name"), title)
    area = files_pkg.file_area(db)
    limit = area.limits().max_upload_bytes or NO_LIMIT_CEILING
    reader = _Reader(db, area, user, conversation_id, tool_permissions(config), limit)

    included: list[tuple[_Entry, bytes | None]] = []
    left_out: list[tuple[str, str]] = []
    total = 0
    for entry in entries:
        if entry.is_dir:
            included.append((entry, None))
            continue
        try:
            data = reader.read(entry)
        except _LeftOut as reason:
            left_out.append((entry.path, str(reason)))
            continue
        if total + len(data) > limit:
            left_out.append(
                (entry.path, f"it would take the archive past the limit of {limit:,} bytes.")
            )
            continue
        total += len(data)
        included.append((entry, data))

    if not any(not entry.is_dir for entry, _ in included):
        text = "The archive was not made: nothing could be put in it."
        return "\n".join([text, *_left_out_lines(left_out)]), True

    scope = ToolScope.server(area, user, conversation_id=conversation_id, db=db)
    try:
        scope.check_space(total)
        with scope.staging() as staging:
            staged = staging / "archive.zip"
            _write_zip(staged, included)
            size = staged.stat().st_size
            target = scope.resolve(f"archives/{uuid.uuid4().hex}/{name}")
            _, file_id = scope.write_artefact(
                target, partial(_copy, staged), title=title, kind="archive", mime_type=ZIP_MIME
            )
    except files_db.QuotaExceeded as exc:
        return f"The archive was not saved: {exc}", True
    assert file_id is not None  # the server scope always records the file
    card = Card(
        file_id=file_id,
        conversation_id=conversation_id or 0,
        name=name,
        title=title,
        type=ZIP_MIME,
        kind=Kind.OTHER.value,
        size=size,
    )
    return _answer(card, included, left_out), False
