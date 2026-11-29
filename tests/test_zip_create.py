"""create_zip through the tool registry, on SQLite and (marked postgres) PostgreSQL.

* The archive is built from the answered sources (a file of the sender's, a file of
  the conversation, a resource the conversation inherits from its project, a link one
  of the sender's MCP servers returned, a public web address, text the model writes)
  with the folders asked for, kept in the sender's files as a file of the conversation
  (kind ``archive``, ``application/zip``) and offered with a download card.
* Every entry path is made safe before anything is fetched or written; a path problem
  refuses the whole archive. A source that fails is left out and named with its reason;
  when nothing is left no archive is made.
* Links go through the preview's fetch guard, web addresses through a public-only guard
  built from it, and a web address needs the web tools as well (server mode).
* Limits: entries, size per entry and in total, the quota, the time for fetching.

Every fetch is a stub or is refused by the guard before any connection: no live call.
"""

from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from spark import files as files_pkg
from spark import mode
from spark.database import conversation_members, conversations
from spark.database import files as files_db
from spark.database import projects as projects_db
from spark.database.scope import Role
from spark.identity.permissions import USER, role_permissions
from spark.mode import Mode
from spark.preview import guard
from spark.preview.guard import Fetched, LinkRefused, McpOrigin
from spark.preview.kinds import Kind
from spark.preview.service import parse_card
from spark.tools import zip_create
from spark.tools.registry import (
    PERMISSIONS_KEY,
    execute_builtin_tool,
    get_builtin_tools,
    tool_category,
)

ADA = "user-ada-0001"
CORA = "user-cora-0002"
SAM = "user-sam-0004"

KVASIR = McpOrigin(name="kvasir", scheme="https", host="kvasir.example.org", port=443)


class _Settings:
    def __init__(self, values: dict[str, Any]) -> None:
        self.values = values

    def get(self, key: str, default: Any = None, **_: Any) -> Any:
        return self.values.get(key, default)


@pytest.fixture
def bridge(spark_db_settings: Any) -> Iterator[Any]:
    from spark.db.standalone import open_standalone

    handle = open_standalone(spark_db_settings, auto_migrate=False)
    try:
        yield handle.sync_db
    finally:
        handle.close()


@pytest.fixture
def settings(tmp_path: Path) -> Iterator[_Settings]:
    values = _Settings({"files.root": str(tmp_path / "volume"), "files.quota_mb": 0})
    files_pkg.configure(values, data_dir=tmp_path, runtime_mode=Mode.PERSONAL)
    try:
        yield values
    finally:
        files_pkg.reset()


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch, settings: _Settings) -> None:
    monkeypatch.setattr(mode, "current_mode", lambda: Mode.SERVER)
    monkeypatch.setattr(mode, "is_server", lambda: True)


@pytest.fixture
def conversation(bridge: Any, settings: _Settings) -> int:
    cid: int = bridge.call(conversations.create_conversation, "Talk", "stub/model", ADA)
    bridge.call(conversation_members.share, ADA, cid, CORA, Role.CONTRIBUTOR)
    return cid


class StubFetcher:
    """Stands in for the fetch guard: answers from a table, records each call."""

    def __init__(self, answers: dict[str, bytes | Exception] | None = None) -> None:
        self.answers = answers or {}
        self.calls: list[tuple[str, list[McpOrigin], int | None, float]] = []

    def __call__(
        self,
        url: str,
        origins: list[McpOrigin],
        *,
        max_bytes: int | None,
        timeout: float = guard.DEFAULT_TIMEOUT,
    ) -> Fetched:
        self.calls.append((url, list(origins), max_bytes, timeout))
        answer = self.answers.get(url, LinkRefused("The link could not be reached."))
        if isinstance(answer, Exception):
            raise answer
        guard.match_origin(url, origins)
        if max_bytes is not None and len(answer) > max_bytes:
            raise LinkRefused(f"The document is larger than the attachment limit of {max_bytes}.")
        return Fetched(answer, "text/plain", "text/plain", Kind.TEXT, "page.txt", url)


@pytest.fixture
def fetcher(monkeypatch: pytest.MonkeyPatch) -> StubFetcher:
    stub = StubFetcher()
    monkeypatch.setattr(zip_create, "fetch_link", stub)
    monkeypatch.setattr(zip_create, "link_origins", lambda permissions: [KVASIR])
    return stub


def config(
    bridge: Any,
    user: str = ADA,
    cid: int | None = None,
    *,
    permissions: Any = None,
    archives: dict[str, Any] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "embedded_tools": {"archives": archives or {}},
        "_user_guid": user,
        "_files_db": bridge,
        PERMISSIONS_KEY: permissions if permissions is not None else role_permissions(USER),
    }
    if cid is not None:
        out["_kg_conversation_id"] = cid
    return out


def run(args: dict[str, Any], cfg: dict[str, Any]) -> tuple[str, bool]:
    return execute_builtin_tool("create_zip", args, cfg)


def upload(bridge: Any, user: str, name: str, data: bytes, cid: int | None = None) -> int:
    area = files_pkg.file_area(bridge)
    return area.save(
        user, f"uploads/{name}", data, filename=name, mime_type="text/plain", conversation_id=cid
    )


def archived(bridge: Any, user: str, file_id: int) -> tuple[Any, dict[str, bytes], list[str]]:
    """The stored row, each file entry's bytes, and the folder entries, reopened with zipfile."""
    row = bridge.call(files_db.get_user_file, user, file_id)
    assert row is not None
    with files_pkg.file_store().open(user, str(row["storage_key"])) as handle:
        raw = handle.read()
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        assert zf.testzip() is None
        files = {i.filename: zf.read(i) for i in zf.infolist() if not i.is_dir()}
        folders = [i.filename for i in zf.infolist() if i.is_dir()]
    return row, files, folders


def only_files(bridge: Any, user: str) -> list[Any]:
    return list(bridge.call(files_db.list_user_files, user))


# -- Offering and the category ------------------------------------------------------------


class TestOffered:
    def test_in_the_archives_category_and_offered_by_default(self, settings: _Settings) -> None:
        assert tool_category("create_zip") == "archives"
        names = {t["name"] for t in get_builtin_tools({"embedded_tools": {}})}
        assert "create_zip" in names

    def test_offered_without_allowed_paths_but_not_without_a_file_area(self) -> None:
        files_pkg.reset()
        names = {t["name"] for t in get_builtin_tools({"embedded_tools": {}})}
        assert "create_zip" not in names

    @pytest.mark.parametrize("value", [False, "false"])
    def test_the_create_setting_turns_it_off(self, settings: _Settings, value: Any) -> None:
        cfg = {"embedded_tools": {"archives": {"create": value}}}
        assert "create_zip" not in {t["name"] for t in get_builtin_tools(cfg)}

    def test_archives_disabled_turns_it_off(self, settings: _Settings) -> None:
        cfg = {"embedded_tools": {"archives": {"enabled": False}}}
        assert "create_zip" not in {t["name"] for t in get_builtin_tools(cfg)}

    def test_running_it_while_turned_off_is_refused(self, bridge: Any, conversation: int) -> None:
        text, error = run(
            {"title": "T", "entries": [{"path": "a.txt", "text": "x"}]},
            config(bridge, cid=conversation, archives={"create": False}),
        )
        assert error is True and "not enabled" in text
        assert only_files(bridge, ADA) == []

    def test_definition_requires_title_and_entries(self) -> None:
        [tool] = zip_create.get_tools()
        assert tool["name"] == "create_zip"
        assert set(tool["inputSchema"]["required"]) == {"title", "entries"}


# -- Building an archive ----------------------------------------------------------------


class TestBuild:
    def test_folders_and_every_source_kind(
        self, bridge: Any, conversation: int, fetcher: StubFetcher
    ) -> None:
        own = upload(bridge, ADA, "notes.txt", b"my notes")
        theirs = upload(bridge, CORA, "shared.txt", b"cora's file", conversation)
        fetcher.answers = {
            "https://kvasir.example.org/document-links/v1/abc": b"kvasir document",
            "https://www.example.com/page.html": b"<p>a web page</p>",
        }
        text, error = run(
            {
                "title": "Research pack",
                "entries": [
                    {"path": "notes/notes.txt", "file_id": own},
                    {"path": "notes/shared.txt", "file_id": theirs},
                    {
                        "path": "sources/kvasir/doc.txt",
                        "link": "https://kvasir.example.org/document-links/v1/abc",
                    },
                    {"path": "sources/web/page.html", "url": "https://www.example.com/page.html"},
                    {"path": "README.md", "text": "# Pack\nmade by SPARK"},
                    {"path": "empty/"},
                ],
            },
            config(bridge, cid=conversation),
        )
        assert error is False, text
        card = parse_card(text)
        assert card is not None
        assert (card.kind, card.type, card.conversation_id, card.name) == (
            "other",
            "application/zip",
            conversation,
            "Research pack.zip",
        )
        row, files, folders = archived(bridge, ADA, card.file_id)
        assert (row["kind"], row["title"], row["mime_type"], row["conversation_id"]) == (
            "archive",
            "Research pack",
            "application/zip",
            conversation,
        )
        assert row["source"] == "created"
        assert files == {
            "notes/notes.txt": b"my notes",
            "notes/shared.txt": b"cora's file",
            "sources/kvasir/doc.txt": b"kvasir document",
            "sources/web/page.html": b"<p>a web page</p>",
            "README.md": "# Pack\nmade by SPARK".encode(),
        }
        assert folders == ["empty/"]
        assert int(row["size_bytes"]) == card.size
        first = text.splitlines()[0]
        assert '"Research pack"' in first and f"file {card.file_id}" in first
        for line in ("- notes/notes.txt (8 bytes)", "- empty/ (folder)", "- README.md (20 bytes)"):
            assert line in text
        assert "Left out" not in text
        # The web address went through a guard of its own host, with no private address.
        [web] = [c for c in fetcher.calls if c[0].startswith("https://www.example.com")]
        assert web[1] == [McpOrigin(name="web", scheme="https", host="www.example.com", port=443)]
        [link] = [c for c in fetcher.calls if c[0].startswith("https://kvasir")]
        assert link[1] == [KVASIR]

    def test_a_given_name_gets_a_zip_suffix(self, bridge: Any, conversation: int) -> None:
        text, error = run(
            {"title": "T", "name": "../bundle", "entries": [{"path": "a.txt", "text": "x"}]},
            config(bridge, cid=conversation),
        )
        assert error is False, text
        card = parse_card(text)
        assert card is not None and card.name == "bundle.zip"
        text, error = run(
            {"title": "T", "name": "pack.ZIP", "entries": [{"path": "a.txt", "text": "x"}]},
            config(bridge, cid=conversation),
        )
        card = parse_card(text)
        assert card is not None and card.name == "pack.ZIP"

    def test_outside_a_conversation_there_is_no_card(
        self, bridge: Any, settings: _Settings
    ) -> None:
        text, error = run(
            {"title": "Loose", "entries": [{"path": "a.txt", "text": "x"}]}, config(bridge)
        )
        assert error is False, text
        assert parse_card(text) is None
        [row] = only_files(bridge, ADA)
        assert row["kind"] == "archive" and row["conversation_id"] is None

    def test_a_title_is_required(self, bridge: Any, conversation: int) -> None:
        text, error = run(
            {"entries": [{"path": "a.txt", "text": "x"}]}, config(bridge, cid=conversation)
        )
        assert error is True and "title is required" in text
        assert only_files(bridge, ADA) == []

    def test_without_a_signed_in_user(self, settings: _Settings) -> None:
        text, error = execute_builtin_tool(
            "create_zip",
            {"title": "T", "entries": [{"path": "a.txt", "text": "x"}]},
            {"embedded_tools": {}},
        )
        assert error is True and "signed-in user" in text

    def test_project_resource_the_conversation_inherits(
        self, bridge: Any, settings: _Settings
    ) -> None:
        project = bridge.call(projects_db.create_project, ADA, "Plan")
        area = files_pkg.file_area(bridge)
        resource = area.save(
            ADA,
            f"projects/{project}/brief.txt",
            io.BytesIO(b"project brief"),
            filename="brief.txt",
            mime_type="text/plain",
            source="project",
        )
        bridge.call(projects_db.add_resource, ADA, project, resource)
        other = bridge.call(projects_db.create_project, ADA, "Other")
        stray = area.save(
            ADA,
            f"projects/{other}/stray.txt",
            io.BytesIO(b"other project"),
            filename="stray.txt",
            mime_type="text/plain",
            source="project",
        )
        bridge.call(projects_db.add_resource, ADA, other, stray)
        from spark.database import project_members as members_db
        from spark.projects.access import ProjectRole, ShareScope

        bridge.call(
            members_db.share,
            ADA,
            project,
            CORA,
            ProjectRole.CONTRIBUTOR,
            ShareScope.ALL_CONVERSATIONS,
        )
        cid = bridge.call(conversations.create_conversation, "c", "model-a", CORA)
        bridge.call(projects_db.place_conversation, CORA, cid, project)

        text, error = run(
            {
                "title": "Brief",
                "entries": [
                    {"path": "brief.txt", "file_id": resource},
                    {"path": "stray.txt", "file_id": stray},
                ],
            },
            config(bridge, CORA, cid),
        )
        assert error is False, text
        card = parse_card(text)
        assert card is not None
        _, files, _ = archived(bridge, CORA, card.file_id)
        assert files == {"brief.txt": b"project brief"}
        assert f"- stray.txt: file {stray} is not one of your files" in text


# -- Entry paths ------------------------------------------------------------------------


UNSAFE_PATHS = [
    "",
    "../escape.txt",
    "a/../../escape.txt",
    "a/./b.txt",
    "/etc/passwd",
    "C:/Windows/win.ini",
    "c:relative.txt",
    "a\\b.txt",
    "a//b.txt",
    "a/b\x00.txt",
    "line\nbreak.txt",
    "bidi\u202e.txt",
    "folder./a.txt",
    " lead.txt",
    "trail.txt ",
    "stream.txt:hidden",
    "x" * 241,
    ".",
    "..",
    "/",
]


class TestPaths:
    @pytest.mark.parametrize("path", UNSAFE_PATHS)
    def test_an_unsafe_path_refuses_the_whole_archive(
        self, bridge: Any, conversation: int, fetcher: StubFetcher, path: str
    ) -> None:
        text, error = run(
            {
                "title": "T",
                "entries": [
                    {"path": "good.txt", "link": "https://kvasir.example.org/d/1"},
                    {"path": path, "text": "x"},
                ],
            },
            config(bridge, cid=conversation),
        )
        assert error is True and text.startswith("The archive was not made:"), text
        assert fetcher.calls == []  # nothing fetched before the paths are checked
        assert only_files(bridge, ADA) == []

    @pytest.mark.parametrize("path", ["a/b/c.txt", "deep/folder/", "name with spaces.txt"])
    def test_safe_paths(self, path: str) -> None:
        assert zip_create.safe_entry_path(path) == (path, path.endswith("/"))

    @pytest.mark.parametrize(
        "entries",
        [
            [{"path": "a.txt", "text": "1"}, {"path": "a.txt", "text": "2"}],
            [{"path": "A.txt", "text": "1"}, {"path": "a.TXT", "text": "2"}],
            [{"path": "a", "text": "1"}, {"path": "a/b.txt", "text": "2"}],
            [{"path": "a/b.txt", "text": "1"}, {"path": "a", "text": "2"}],
            [{"path": "d/", "text": "1"}],
            [{"path": "d/"}, {"path": "d/"}],
            [{"path": "d/"}, {"path": "d", "text": "x"}],
            [{"path": "a.txt"}],
            [{"path": "a.txt", "text": "1", "url": "https://www.example.com/"}],
            [{"path": "a.txt", "file_id": "seven"}],
            ["a.txt"],
            [],
        ],
    )
    def test_conflicts_and_bad_entries_refuse_the_whole_archive(
        self, bridge: Any, conversation: int, entries: list[Any]
    ) -> None:
        text, error = run({"title": "T", "entries": entries}, config(bridge, cid=conversation))
        assert error is True and text.startswith("The archive was not made:"), text
        assert only_files(bridge, ADA) == []

    def test_too_many_entries(self, bridge: Any, conversation: int) -> None:
        entries = [{"path": f"f{n}.txt", "text": "x"} for n in range(zip_create.MAX_ENTRIES + 1)]
        text, error = run({"title": "T", "entries": entries}, config(bridge, cid=conversation))
        assert error is True and f"at most {zip_create.MAX_ENTRIES}" in text
        text, error = run({"title": "T", "entries": entries[:-1]}, config(bridge, cid=conversation))
        assert error is False, text

    def test_entries_must_be_a_list(self, bridge: Any, conversation: int) -> None:
        text, error = run(
            {"title": "T", "entries": {"path": "a.txt"}}, config(bridge, cid=conversation)
        )
        assert error is True and text.startswith("The archive was not made:")


# -- Sources that fail ------------------------------------------------------------------


class TestLeftOut:
    def test_a_failing_source_is_left_out_and_named(
        self, bridge: Any, conversation: int, fetcher: StubFetcher
    ) -> None:
        fetcher.answers = {"https://kvasir.example.org/d/1": LinkRefused("The link answered 404.")}
        text, error = run(
            {
                "title": "T",
                "entries": [
                    {"path": "kept.txt", "text": "kept"},
                    {"path": "gone.txt", "link": "https://kvasir.example.org/d/1"},
                    {"path": "missing.txt", "file_id": 99999},
                ],
            },
            config(bridge, cid=conversation),
        )
        assert error is False, text
        card = parse_card(text)
        assert card is not None
        _, files, _ = archived(bridge, ADA, card.file_id)
        assert files == {"kept.txt": b"kept"}
        assert "Left out:" in text
        assert "- gone.txt: The link answered 404." in text
        assert "- missing.txt: file 99999 is not one of your files" in text

    def test_when_nothing_is_left_no_archive_is_made(
        self, bridge: Any, conversation: int, fetcher: StubFetcher
    ) -> None:
        text, error = run(
            {
                "title": "T",
                "entries": [
                    {"path": "empty/"},
                    {"path": "gone.txt", "link": "https://kvasir.example.org/d/1"},
                ],
            },
            config(bridge, cid=conversation),
        )
        assert error is True and "nothing could be put in it" in text
        assert "- gone.txt: The link could not be reached." in text
        assert only_files(bridge, ADA) == []

    def test_another_users_file_is_left_out(self, bridge: Any, conversation: int) -> None:
        elsewhere = bridge.call(conversations.create_conversation, "Sam's", "stub/model", SAM)
        private = upload(bridge, SAM, "private.txt", b"sam's secret", elsewhere)
        loose = upload(bridge, SAM, "loose.txt", b"sam's other secret")
        text, error = run(
            {
                "title": "T",
                "entries": [
                    {"path": "a.txt", "text": "x"},
                    {"path": "p.txt", "file_id": private},
                    {"path": "l.txt", "file_id": loose},
                ],
            },
            config(bridge, cid=conversation),
        )
        assert error is False, text
        card = parse_card(text)
        assert card is not None
        _, files, _ = archived(bridge, ADA, card.file_id)
        assert files == {"a.txt": b"x"}
        assert "secret" not in text
        assert f"- p.txt: file {private} is not one of your files" in text
        assert f"- l.txt: file {loose} is not one of your files" in text

    def test_a_conversation_file_needs_the_conversation(
        self, bridge: Any, conversation: int
    ) -> None:
        theirs = upload(bridge, CORA, "shared.txt", b"cora's file", conversation)
        # Outside the conversation, Cora's file is not Ada's to use.
        text, error = run(
            {
                "title": "T",
                "entries": [{"path": "a.txt", "text": "x"}, {"path": "s.txt", "file_id": theirs}],
            },
            config(bridge),
        )
        assert error is False and f"- s.txt: file {theirs} is not one of your files" in text

    def test_a_link_refused_by_the_real_guard(
        self, bridge: Any, conversation: int, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The real guard, with no MCP server connected: refused before any connection.
        monkeypatch.setattr(zip_create, "link_origins", lambda permissions: [])
        text, error = run(
            {
                "title": "T",
                "entries": [
                    {"path": "a.txt", "text": "x"},
                    {"path": "doc.pdf", "link": "https://kvasir.example.org/d/1"},
                ],
            },
            config(bridge, cid=conversation),
        )
        assert error is False, text
        assert "- doc.pdf: Links can be shown only from MCP servers you are connected to" in text

    def test_a_link_on_another_host_than_the_mcp_servers(
        self, bridge: Any, conversation: int, fetcher: StubFetcher
    ) -> None:
        fetcher.answers = {"https://evil.example.net/x": b"never"}
        text, error = run(
            {
                "title": "T",
                "entries": [
                    {"path": "a.txt", "text": "x"},
                    {"path": "x.txt", "link": "https://evil.example.net/x"},
                ],
            },
            config(bridge, cid=conversation),
        )
        assert error is False and "- x.txt: Links can be shown only from the hosts" in text


# -- Web addresses ----------------------------------------------------------------------


def _refusing_resolver(address: str) -> Any:
    def resolve(host: str, port: int) -> list[str]:
        return [address]

    return resolve


class TestWeb:
    @pytest.mark.parametrize(
        "address", ["127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "::1", "fd00::1"]
    )
    def test_a_private_address_is_refused_by_the_web_guard(self, address: str) -> None:
        with pytest.raises(LinkRefused, match="private or local"):
            zip_create.fetch_web(
                "https://intranet.example.com/x",
                max_bytes=1000,
                timeout=1.0,
                fetcher=guard.fetch,
                resolver=_refusing_resolver(address),
            )

    @pytest.mark.parametrize(
        "url",
        [
            "ftp://www.example.com/x",
            "file:///etc/passwd",
            "https://user:secret@www.example.com/x",
            "https:///nohost",
            "javascript:alert(1)",
        ],
    )
    def test_a_bad_web_address_is_refused(self, url: str) -> None:
        with pytest.raises(LinkRefused):
            zip_create.web_origin(url)

    def test_an_ip_literal_on_a_private_network_is_refused(self) -> None:
        with pytest.raises(LinkRefused, match="private or local"):
            zip_create.fetch_web(
                "http://127.0.0.1:8080/admin", max_bytes=1000, timeout=1.0, fetcher=guard.fetch
            )

    def test_a_web_address_refused_in_the_tool_is_left_out(
        self, bridge: Any, conversation: int, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        text, error = run(
            {
                "title": "T",
                "entries": [
                    {"path": "a.txt", "text": "x"},
                    {"path": "meta.json", "url": "http://169.254.169.254/latest/meta-data"},
                ],
            },
            config(bridge, cid=conversation),
        )
        assert error is False, text
        assert "- meta.json: The link's host resolves to a private or local address" in text


# -- Limits -----------------------------------------------------------------------------


class TestLimits:
    def test_an_entry_past_the_attachment_limit_is_left_out(
        self, bridge: Any, conversation: int, settings: _Settings
    ) -> None:
        big = upload(bridge, ADA, "big.txt", b"x" * 2000)
        settings.values["files.max_upload_mb"] = 0.001  # 1,048 bytes
        text, error = run(
            {
                "title": "T",
                "entries": [
                    {"path": "small.txt", "text": "small"},
                    {"path": "big.txt", "file_id": big},
                    {"path": "big2.txt", "text": "y" * 2000},
                ],
            },
            config(bridge, cid=conversation),
        )
        assert error is False, text
        assert "- big.txt: it is larger than the limit of 1,048 bytes" in text
        assert "- big2.txt: it is larger than the limit of 1,048 bytes" in text

    def test_the_total_past_the_limit_leaves_out_the_rest(
        self, bridge: Any, conversation: int, settings: _Settings
    ) -> None:
        settings.values["files.max_upload_mb"] = 0.001  # 1,048 bytes
        text, error = run(
            {
                "title": "T",
                "entries": [
                    {"path": "one.txt", "text": "a" * 600},
                    {"path": "two.txt", "text": "b" * 600},
                    {"path": "three.txt", "text": "c" * 300},
                ],
            },
            config(bridge, cid=conversation),
        )
        assert error is False, text
        card = parse_card(text)
        assert card is not None
        _, files, _ = archived(bridge, ADA, card.file_id)
        assert set(files) == {"one.txt", "three.txt"}
        assert "- two.txt: it would take the archive past the limit of 1,048 bytes" in text

    def test_fetches_are_given_the_limit_and_the_time_left(
        self, bridge: Any, conversation: int, fetcher: StubFetcher, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = iter([0.0, 100.0, 125.0])
        monkeypatch.setattr(zip_create, "_now", lambda: next(clock, 125.0))
        fetcher.answers = {
            "https://kvasir.example.org/d/1": b"one",
            "https://kvasir.example.org/d/2": b"two",
            "https://kvasir.example.org/d/3": b"three",
        }
        text, error = run(
            {
                "title": "T",
                "entries": [
                    {"path": "1.txt", "link": "https://kvasir.example.org/d/1"},
                    {"path": "2.txt", "link": "https://kvasir.example.org/d/2"},
                    {"path": "3.txt", "link": "https://kvasir.example.org/d/3"},
                ],
            },
            config(bridge, cid=conversation),
        )
        assert error is False, text
        timeouts = [call[3] for call in fetcher.calls]
        assert timeouts == [zip_create.FETCH_TIMEOUT, 20.0]
        assert all(call[2] is not None for call in fetcher.calls)
        assert "- 3.txt: the time for fetching ran out" in text

    def test_quota_exceeded_makes_no_archive(
        self, bridge: Any, conversation: int, settings: _Settings
    ) -> None:
        settings.values["files.quota_mb"] = 0.0001  # about 100 bytes
        text, error = run(
            {"title": "T", "entries": [{"path": "a.txt", "text": "z" * 400}]},
            config(bridge, cid=conversation),
        )
        assert error is True and text.startswith("The archive was not saved: Storage quota")
        assert only_files(bridge, ADA) == []


# -- Server mode: permissions, scoping and quota ----------------------------------------


class TestServer:
    def test_refused_without_the_archives_permission(
        self, bridge: Any, conversation: int, server: None
    ) -> None:
        cfg = config(bridge, cid=conversation, permissions=frozenset({"spark.tools.web"}))
        assert "create_zip" not in {t["name"] for t in get_builtin_tools(cfg)}
        text, error = run({"title": "T", "entries": [{"path": "a.txt", "text": "x"}]}, cfg)
        assert error is True and "your role does not allow archives tools" in text
        assert only_files(bridge, ADA) == []

    def test_offered_with_the_archives_permission(
        self, bridge: Any, conversation: int, server: None
    ) -> None:
        cfg = config(bridge, cid=conversation, permissions=frozenset({"spark.tools.archives"}))
        assert "create_zip" in {t["name"] for t in get_builtin_tools(cfg)}
        text, error = run({"title": "T", "entries": [{"path": "a.txt", "text": "x"}]}, cfg)
        assert error is False, text
        [row] = only_files(bridge, ADA)
        assert (row["kind"], row["user_guid"]) == ("archive", ADA)
        assert f"file {row['id']}" in text

    def test_a_web_address_needs_the_web_permission(
        self, bridge: Any, conversation: int, server: None, fetcher: StubFetcher
    ) -> None:
        fetcher.answers = {"https://www.example.com/p": b"page"}
        entries = [
            {"path": "a.txt", "text": "x"},
            {"path": "p.html", "url": "https://www.example.com/p"},
        ]
        cfg = config(bridge, cid=conversation, permissions=frozenset({"spark.tools.archives"}))
        text, error = run({"title": "T", "entries": entries}, cfg)
        assert error is False, text
        assert "- p.html: your role does not allow the web tools" in text
        assert fetcher.calls == []

        both = frozenset({"spark.tools.archives", "spark.tools.web"})
        text, error = run(
            {"title": "U", "entries": entries}, config(bridge, cid=conversation, permissions=both)
        )
        assert error is False and "Left out" not in text
        assert [c[0] for c in fetcher.calls] == ["https://www.example.com/p"]

    def test_the_quota_is_charged(
        self, bridge: Any, conversation: int, server: None, settings: _Settings
    ) -> None:
        cfg = config(bridge, cid=conversation, permissions=frozenset({"spark.tools.archives"}))
        before = bridge.call(files_db.get_usage, ADA)
        text, error = run({"title": "T", "entries": [{"path": "a.txt", "text": "x" * 50}]}, cfg)
        assert error is False, text
        [row] = only_files(bridge, ADA)
        assert bridge.call(files_db.get_usage, ADA) == before + int(row["size_bytes"])

    def test_another_users_file_is_left_out_in_server_mode(
        self, bridge: Any, conversation: int, server: None
    ) -> None:
        loose = upload(bridge, SAM, "loose.txt", b"sam's secret")
        cfg = config(bridge, cid=conversation, permissions=frozenset({"spark.tools.archives"}))
        text, error = run(
            {
                "title": "T",
                "entries": [{"path": "a.txt", "text": "x"}, {"path": "l.txt", "file_id": loose}],
            },
            cfg,
        )
        assert error is False and f"- l.txt: file {loose} is not one of your files" in text
        assert "secret" not in text

    def test_server_quota_exceeded(
        self, bridge: Any, conversation: int, server: None, settings: _Settings
    ) -> None:
        settings.values["files.quota_mb"] = 0.0001
        cfg = config(bridge, cid=conversation, permissions=frozenset({"spark.tools.archives"}))
        text, error = run({"title": "T", "entries": [{"path": "a.txt", "text": "z" * 400}]}, cfg)
        assert error is True and text.startswith("The archive was not saved: Storage quota")
        assert only_files(bridge, ADA) == []


# -- The setting, the Settings card and the main menu -------------------------------------


class TestSetting:
    def test_the_instance_setting_is_a_toggle_on_by_default(self) -> None:
        from spark.instance_settings import registry

        assert registry.coerce("embedded_tools.archives.create", "false") is False
        assert registry.coerce("embedded_tools.archives.create", True) is True
        spec = registry.spec("embedded_tools.archives.create")
        assert spec.default is True

    @pytest.mark.parametrize(
        ("stored", "shown"), [(None, "true"), (False, "false"), (True, "true")]
    )
    def test_the_archives_card_offers_it(self, stored: Any, shown: str) -> None:
        from spark.web.endpoints.settings import _build_tool_categories

        values = {} if stored is None else {"embedded_tools.archives.create": stored}
        card = next(c for c in _build_tool_categories(_Settings(values)) if c["id"] == "archives")
        assert "create_zip" in card["tools"]
        [field] = [f for f in card["extra_fields"] if f["key"] == "embedded_tools.archives.create"]
        assert field["value"] == shown
        assert {o["value"] for o in field["options"]} == {"true", "false"}

    @pytest.mark.parametrize(("create", "counted"), [(True, 1), (False, 0)])
    def test_the_main_menu_counts_it(self, settings: _Settings, create: bool, counted: int) -> None:
        from spark.web.endpoints.main_menu import _get_embedded_tool_summary

        class _Ctx:
            def __init__(self) -> None:
                self.settings = _Settings({"embedded_tools.archives.create": create})

        [arc] = [t for t in _get_embedded_tool_summary(_Ctx()) if t["key"] == "archives"]
        assert arc["total_tool_count"] == 3
        # No allowed paths: only create_zip can be offered, and only when it is on.
        assert arc["tool_count"] == counted


def test_the_chat_page_draws_the_archive_card() -> None:
    import re

    chat = (
        Path(__file__).resolve().parents[1] / "src" / "spark" / "web" / "static" / "js" / "chat.js"
    ).read_text(encoding="utf-8")
    found = re.search(r"const ARTEFACT_TOOLS = new Set\(\[([^\]]*)\]\);", chat)
    assert found is not None
    assert "'create_zip'" in found.group(1)


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        ("/etc/passwd", "starts with '/'"),
        ("/", "starts with '/'"),
        ("a\\b.txt", "backslash"),
        ("C:/x.txt", "colon or drive letter"),
        ("a/../b", "'..'"),
        ("x" * 241, "longer than 240"),
        ("a\tb", "control character"),
        ("a /b", "space"),
    ],
)
def test_each_unsafe_path_says_why(path: str, reason: str) -> None:
    with pytest.raises(zip_create.ZipRefused, match=re.escape(reason)):
        zip_create.safe_entry_path(path)


def test_a_folder_with_a_source_says_why() -> None:
    with pytest.raises(zip_create.ZipRefused, match="takes no source"):
        zip_create.plan_entries([{"path": "d/", "text": "x"}])
