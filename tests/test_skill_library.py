"""One user's skills on a server (SC6 to SC9): the view, the turn's skill source, names
that collide, the cache and the move of the instance folder. Each test runs on SQLite
and (marked postgres) PostgreSQL, in server mode.

Ada owns skills, Rita is shared some, Sam is a stranger. The built-in skill is a
synthetic stand-in in a temporary folder.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conduit.skills import SkillNotFound

from spark import mode
from spark.database import skill_shares
from spark.database import skills as skills_db
from spark.database.skill_shares import EVERYONE, MODIFIER, READER
from spark.mode import DatabaseSettings, Dialect, Mode, RuntimeSettings
from spark.skills import library
from spark.skills.manager import SkillsManager, SkillValidationError
from tests.test_skills_manager import make_skill

ADA, RITA, SAM = "ada-guid", "rita-guid", "sam-guid"


def skill_md(name: str, description: str = "A synthetic skill.", body: str = "Steps.") -> bytes:
    return f"---\nname: {name}\ndescription: {description}\n---\n\n{body}\n".encode()


@pytest.fixture()
def server() -> Iterator[None]:
    mode.configure(RuntimeSettings(Mode.SERVER, DatabaseSettings(Dialect.SQLITE)))
    yield
    mode.reset()


@pytest.fixture()
def manager(tmp_path: Path, server: None) -> SkillsManager:
    make_skill(tmp_path / "bundled", "built-in-charts", description="Draw charts.")
    return SkillsManager(tmp_path / "skills", bundled_dir=tmp_path / "bundled")


async def _create(db: Any, manager: SkillsManager, owner: str, name: str, **kw: Any) -> int:
    files = {"SKILL.md": skill_md(name, **kw)}
    return await library.create_skill(db, manager, owner, name, files)


def _names(view: Any) -> list[str]:
    return [s["name"] for s in view.list_skills()]


class TestView:
    async def test_sections_and_roles(self, spark_db: Any, manager: SkillsManager) -> None:
        mine = await _create(spark_db, manager, ADA, "ada-notes")
        theirs = await _create(spark_db, manager, SAM, "sam-notes")
        await skill_shares.share(spark_db, SAM, theirs, ADA, MODIFIER)
        await _create(spark_db, manager, SAM, "sam-private")

        view = await library.user_view(spark_db, manager, ADA)
        records = {r["name"]: r for r in view.records()}
        assert set(records) == {"built-in-charts", "ada-notes", "sam-notes"}
        assert records["built-in-charts"]["section"] == library.SYSTEM
        assert (records["ada-notes"]["section"], records["ada-notes"]["role"]) == (
            library.MINE,
            "owner",
        )
        assert records["ada-notes"]["id"] == mine
        assert (records["sam-notes"]["section"], records["sam-notes"]["role"]) == (
            library.SHARED,
            MODIFIER,
        )
        assert records["sam-notes"]["owner_guid"] == SAM
        assert _names(view) == ["ada-notes", "built-in-charts", "sam-notes"]

    async def test_a_stranger_sees_only_the_built_in_skills(
        self, spark_db: Any, manager: SkillsManager
    ) -> None:
        await _create(spark_db, manager, ADA, "ada-notes")
        view = await library.user_view(spark_db, manager, SAM)
        assert _names(view) == ["built-in-charts"]
        assert view.get_skill("ada-notes") is None

    async def test_shared_with_everyone_reaches_every_user(
        self, spark_db: Any, manager: SkillsManager
    ) -> None:
        skill_id = await _create(spark_db, manager, ADA, "ada-notes")
        await skill_shares.share(spark_db, ADA, skill_id, EVERYONE, READER)
        view = await library.user_view(spark_db, manager, SAM)
        assert "ada-notes" in _names(view)
        assert (view.record(skill_id) or {})["role"] == READER

    async def test_the_user_skill_reads_as_a_folder(
        self, spark_db: Any, manager: SkillsManager
    ) -> None:
        files = {
            "SKILL.md": skill_md("ada-notes", body="Read notes.md."),
            "notes.md": b"hi",
        }
        await library.create_skill(spark_db, manager, ADA, "ada-notes", files)
        view = await library.user_view(spark_db, manager, ADA)
        assert "Read notes.md." in view.get_body("ada-notes")
        assert view.list_resources("ada-notes") == ["notes.md"]
        assert view.read_resource("ada-notes", "notes.md") == "hi"
        assert view.folders()["ada-notes"].is_relative_to(manager.cache_dir)


class TestNames:
    async def test_a_built_in_name_is_refused(self, spark_db: Any, manager: SkillsManager) -> None:
        with pytest.raises(SkillValidationError, match="built-in"):
            await _create(spark_db, manager, ADA, "built-in-charts")

    async def test_own_wins_over_shared_and_the_earliest_shared_wins(
        self, spark_db: Any, manager: SkillsManager
    ) -> None:
        first = await _create(spark_db, manager, SAM, "dup", description="Sam's.")
        second = await _create(spark_db, manager, RITA, "dup", description="Rita's.")
        await skill_shares.share(spark_db, RITA, second, ADA, READER)
        await skill_shares.share(spark_db, SAM, first, ADA, READER)

        view = await library.user_view(spark_db, manager, ADA)
        assert (view.get_skill("dup") or {})["id"] == first
        shadowed = view.record(second) or {}
        assert shadowed["offered"] is False and shadowed["note"] == library.SHADOWED

        mine = await _create(spark_db, manager, ADA, "dup", description="Ada's.")
        view = await library.user_view(spark_db, manager, ADA)
        assert (view.get_skill("dup") or {})["id"] == mine
        assert [r["offered"] for r in view.records() if r["name"] == "dup"] == [
            True,
            False,
            False,
        ]
        loaded = await view.source(enabled=["dup"]).load_skill("dup")
        assert loaded.summary.description == "Ada's."


class TestTurnSource:
    async def test_offers_system_own_and_shared_enabled_and_nothing_else(
        self, spark_db: Any, manager: SkillsManager
    ) -> None:
        await _create(spark_db, manager, ADA, "ada-notes")
        shared = await _create(spark_db, manager, SAM, "sam-notes")
        await skill_shares.share(spark_db, SAM, shared, ADA, READER)
        await _create(spark_db, manager, SAM, "sam-private")
        await skills_db.set_skill_enabled(spark_db, "sam-notes", False, ADA)

        enabled = await skills_db.resolve_enabled(spark_db, manager, ADA)
        names = [s["name"] for s in enabled]
        assert names == ["ada-notes", "built-in-charts"]
        view = await skills_db.user_view(spark_db, manager, ADA)
        source = view.source(enabled=names)
        assert [s.name for s in await source.list_skills()] == ["ada-notes", "built-in-charts"]
        for refused in ("sam-notes", "sam-private"):
            with pytest.raises(SkillNotFound):
                await source.load_skill(refused)
        assert (await source.load_skill("ada-notes")).body.strip() == "Steps."
        assert await source.origin("ada-notes") == "user"
        assert view.folders()["ada-notes"].is_relative_to(manager.cache_dir)

    async def test_a_lost_share_leaves_the_next_view(
        self, spark_db: Any, manager: SkillsManager
    ) -> None:
        shared = await _create(spark_db, manager, SAM, "sam-notes")
        await skill_shares.share(spark_db, SAM, shared, ADA, READER)
        assert "sam-notes" in _names(await library.user_view(spark_db, manager, ADA))
        await skill_shares.unshare(spark_db, SAM, shared, ADA)
        assert "sam-notes" not in _names(await library.user_view(spark_db, manager, ADA))
        assert manager.view_for(ADA) is not None
        assert "sam-notes" not in _names(manager.view_for(ADA))

    async def test_visible_skills_carry_the_users_switch(
        self, spark_db: Any, manager: SkillsManager
    ) -> None:
        await _create(spark_db, manager, ADA, "ada-notes")
        await skills_db.set_skill_enabled(spark_db, "ada-notes", False, ADA)
        listed = {
            s["name"]: s["enabled"] for s in await skills_db.visible_skills(spark_db, manager, ADA)
        }
        assert listed == {"ada-notes": False, "built-in-charts": True}


class TestCache:
    async def test_a_new_revision_replaces_the_old_copy(
        self, spark_db: Any, manager: SkillsManager
    ) -> None:
        files = {"SKILL.md": skill_md("ada-notes"), "t.docx": b"PK\x03\x04\x00binary"}
        skill_id = await library.create_skill(spark_db, manager, ADA, "ada-notes", files)
        view = await library.user_view(spark_db, manager, ADA)
        first = view.folders()["ada-notes"]
        assert (first / "t.docx").read_bytes() == b"PK\x03\x04\x00binary"

        new = {"SKILL.md": skill_md("ada-notes", description="Changed.")}
        await library.replace_skill(spark_db, manager, ADA, skill_id, new)
        view = await library.user_view(spark_db, manager, ADA)
        second = view.folders()["ada-notes"]
        assert second != first and not first.exists()
        assert (view.get_skill("ada-notes") or {})["description"] == "Changed."

    async def test_replace_checks_the_role_and_keeps_the_name(
        self, spark_db: Any, manager: SkillsManager
    ) -> None:
        skill_id = await _create(spark_db, manager, ADA, "ada-notes")
        await skill_shares.share(spark_db, ADA, skill_id, RITA, READER)
        new = {"SKILL.md": skill_md("ada-notes", description="Changed.")}
        with pytest.raises(skill_shares.SkillNotPermitted):
            await library.replace_skill(spark_db, manager, RITA, skill_id, new)
        with pytest.raises(skill_shares.SkillNotFound):
            await library.replace_skill(spark_db, manager, SAM, skill_id, new)
        renamed = {"SKILL.md": skill_md("other-name")}
        with pytest.raises(SkillValidationError):
            await library.replace_skill(spark_db, manager, ADA, skill_id, renamed)


class TestUpgradeMove:
    async def test_instance_skills_move_to_the_owner_shared_read_only(
        self, spark_db: Any, manager: SkillsManager
    ) -> None:
        make_skill(manager.user_dir, "team-style", description="House style.")
        (manager.user_dir / "team-style" / "guide.md").write_text("Guide.", encoding="utf-8")
        (manager.user_dir / "broken").mkdir()
        manager.reload()
        # Before the move every user is offered it, as in earlier releases.
        before = await library.user_view(spark_db, manager, SAM)
        assert "team-style" in _names(before)
        assert (before.get_skill("team-style") or {})["legacy"] is True

        assert await library.adopt_instance_skills(spark_db, manager, ADA) == ["team-style"]
        assert not (manager.user_dir / "team-style").exists()
        aside = list(manager.user_dir.glob(".adopted-*/team-style/SKILL.md"))
        assert len(aside) == 1
        assert (manager.user_dir / "broken").is_dir()  # not a skill: left where it was

        mine = await library.user_view(spark_db, manager, ADA)
        record = mine.get_skill("team-style") or {}
        assert record["section"] == library.MINE and record["role"] == "owner"
        assert mine.read_resource("team-style", "guide.md") == "Guide."
        theirs = await library.user_view(spark_db, manager, SAM)
        shared = theirs.get_skill("team-style") or {}
        assert (shared["section"], shared["role"]) == (library.SHARED, READER)
        assert await library.adopt_instance_skills(spark_db, manager, ADA) == []

    async def test_the_move_is_idempotent_per_owner_and_name(
        self, spark_db: Any, manager: SkillsManager
    ) -> None:
        await _create(spark_db, manager, ADA, "team-style")
        make_skill(manager.user_dir, "team-style")
        manager.reload()
        assert await library.adopt_instance_skills(spark_db, manager, ADA) == ["team-style"]
        assert len(await skills_db.visible_user_skills(spark_db, ADA)) == 1

    async def test_nothing_moves_without_an_owner(
        self, spark_db: Any, manager: SkillsManager
    ) -> None:
        make_skill(manager.user_dir, "team-style")
        manager.reload()
        assert await library.adopt_instance_skills(spark_db, manager, "") == []
        assert (manager.user_dir / "team-style").is_dir()


class TestPersonalMode:
    async def test_the_view_is_the_manager(self, spark_db: Any, tmp_path: Path) -> None:
        manager = SkillsManager(tmp_path / "skills")
        assert await library.user_view(spark_db, manager, ADA) is manager
        assert library.system_view(manager) is manager


class TestFiles:
    def test_paths_are_checked(self) -> None:
        good = {"SKILL.md": skill_md("ada-notes")}
        assert library.check_skill_files("ada-notes", good).name == "ada-notes"
        for path in ("../escape.md", "/abs.md", "C:/x.md", "a\\b.md", "a b.md"):
            with pytest.raises(SkillValidationError):
                library.check_skill_files("ada-notes", {**good, path: b"x"})
        with pytest.raises(SkillValidationError):
            library.check_skill_files("ada-notes", {"notes.md": b"x"})
        with pytest.raises(SkillValidationError):
            library.check_skill_files("Bad Name", good)


class TestChatTurn:
    """A chat turn on a server offers the turn user's skills: built-in, own and shared."""

    def test_the_turns_system_prompt_lists_the_users_skills_only(
        self, sync_db: Any, manager: SkillsManager
    ) -> None:
        from spark.core.conversation_manager import ConversationManager
        from spark.skills.manager import set_skills_manager
        from tests.model_helpers import FakeModels
        from tests.test_conversation_manager import StubLLMService

        def create(owner: str, name: str) -> int:
            files = {"SKILL.md": skill_md(name, description=f"The {name} skill.")}
            skill_id: int = sync_db.call(library.create_skill, manager, owner, name, files)
            return skill_id

        create(ADA, "ada-notes")
        shared = create(SAM, "sam-notes")
        sync_db.call(skill_shares.share, SAM, shared, ADA, READER)
        create(SAM, "sam-private")

        set_skills_manager(manager)
        try:
            stub = StubLLMService()
            conversations = ConversationManager(sync_db, FakeModels(stub), max_tool_iterations=5)
            cid = conversations.create_conversation("t", "stub-model", ADA)
            conversations.send_message(cid, "hello", ADA)
        finally:
            set_skills_manager(None)
        assert "ada-notes: The ada-notes skill." in stub.last_system
        assert "sam-notes: The sam-notes skill." in stub.last_system
        assert "built-in-charts: Draw charts." in stub.last_system
        assert "sam-private" not in stub.last_system
