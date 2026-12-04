"""Canned prompts, their folders and their shares in the repositories (SC13, SC14). Each
test runs on SQLite and (marked postgres) PostgreSQL.

Ada owns a prompt; Rita is given it read-only, Max as a modifier, and Sam is a stranger.
System prompts have no owner: everyone reads them, and only a caller who manages System
(``manage_system=True``, the administrator's permission) changes them. Every refusal
here was mutation-checked: weakening the rule it rests on makes a test fail.
"""

from __future__ import annotations

from typing import Any

import pytest

from spark.database import canned_prompts as cp
from spark.database.canned_prompts import NotFound, NotPermitted
from spark.database.skill_shares import EVERYONE, MODIFIER, OWNER, READER

ADA, RITA, MAX, SAM = "ada-guid", "rita-guid", "max-guid", "sam-guid"


@pytest.fixture()
def db(spark_db: Any) -> Any:
    return spark_db


async def _prompt(db: Any, owner: str = ADA, folder: int | None = None) -> int:
    return await cp.create_prompt(db, owner, "Weekly summary", "Summarise the week.", folder)


async def _shared(db: Any) -> int:
    prompt_id = await _prompt(db)
    await cp.share(db, ADA, prompt_id, RITA, READER)
    await cp.share(db, ADA, prompt_id, MAX, MODIFIER)
    return prompt_id


async def _system_prompt(db: Any) -> int:
    return await cp.create_prompt(
        db,
        ADA,
        "House style",
        "Write in the house style.",
        system=True,
        manage_system=True,
    )


class TestPrompts:
    async def test_create_read_edit(self, db: Any) -> None:
        prompt_id = await _prompt(db)
        found = await cp.get_prompt(db, ADA, prompt_id)
        assert found is not None
        assert (found["title"], found["instructions"], found["role"]) == (
            "Weekly summary",
            "Summarise the week.",
            OWNER,
        )
        assert found["system"] is False and found["folder_id"] is None
        await cp.edit_prompt(db, ADA, prompt_id, title="Weekly report", instructions="New.")
        found = await cp.get_prompt(db, ADA, prompt_id)
        assert found is not None and (found["title"], found["instructions"]) == (
            "Weekly report",
            "New.",
        )

    async def test_limits(self, db: Any) -> None:
        with pytest.raises(ValueError):
            await cp.create_prompt(db, ADA, "  ", "x")
        with pytest.raises(ValueError):
            await cp.create_prompt(db, ADA, "t", "   ")
        with pytest.raises(ValueError):
            await cp.create_prompt(db, ADA, "t" * (cp.TITLE_MAX + 1), "x")
        with pytest.raises(ValueError):
            await cp.create_prompt(db, ADA, "t", "x" * (cp.INSTRUCTIONS_MAX + 1))
        prompt_id = await cp.create_prompt(db, ADA, "t" * cp.TITLE_MAX, "x" * cp.INSTRUCTIONS_MAX)
        with pytest.raises(ValueError):
            await cp.edit_prompt(db, ADA, prompt_id, instructions="x" * (cp.INSTRUCTIONS_MAX + 1))

    async def test_an_empty_guid_owns_nothing(self, db: Any) -> None:
        with pytest.raises(NotFound):
            await cp.create_prompt(db, "", "t", "x")
        prompt_id = await _prompt(db)
        await cp.share(db, ADA, prompt_id, EVERYONE, MODIFIER)
        assert await cp.role_of(db, "", prompt_id) is None  # not even everyone's share
        assert await cp.role_of(db, "", await _system_prompt(db)) is None
        listing = await cp.visible(db, "")
        assert listing.prompts == [] and listing.shared == [] and listing.system_prompts == []


class TestScoping:
    async def test_a_stranger_sees_nothing(self, db: Any) -> None:
        prompt_id = await _shared(db)
        folder_id = await cp.create_folder(db, ADA, "Reports")
        assert await cp.get_prompt(db, SAM, prompt_id) is None
        assert await cp.role_of(db, SAM, prompt_id) is None
        for call in (
            cp.edit_prompt(db, SAM, prompt_id, title="x"),
            cp.move_prompt(db, SAM, prompt_id, None),
            cp.delete_prompt(db, SAM, prompt_id),
            cp.shares(db, SAM, prompt_id),
            cp.share(db, SAM, prompt_id, SAM, MODIFIER),
            cp.unshare(db, SAM, prompt_id, RITA),
            cp.transfer(db, SAM, prompt_id, SAM),
            cp.rename_folder(db, SAM, folder_id, "Mine now"),
            cp.move_folder(db, SAM, folder_id, None),
            cp.delete_folder(db, SAM, folder_id, "delete"),
            cp.create_prompt(db, SAM, "t", "x", folder_id),
            cp.create_folder(db, SAM, "Inside", folder_id),
        ):
            with pytest.raises(NotFound):
                await call
        listing = await cp.visible(db, SAM)
        assert listing.prompts == [] and listing.shared == [] and listing.folders == []
        assert (await cp.get_prompt(db, ADA, prompt_id)) is not None

    async def test_a_prompt_cannot_go_into_another_users_folder(self, db: Any) -> None:
        theirs = await cp.create_folder(db, SAM, "Sam's")
        prompt_id = await _prompt(db)
        with pytest.raises(NotFound):
            await cp.move_prompt(db, ADA, prompt_id, theirs)


class TestRoles:
    async def test_a_reader_only_reads(self, db: Any) -> None:
        prompt_id = await _shared(db)
        assert await cp.role_of(db, RITA, prompt_id) == READER
        for call in (
            cp.edit_prompt(db, RITA, prompt_id, title="x"),
            cp.move_prompt(db, RITA, prompt_id, None),
            cp.delete_prompt(db, RITA, prompt_id),
            cp.shares(db, RITA, prompt_id),
            cp.share(db, RITA, prompt_id, SAM, READER),
            cp.unshare(db, RITA, prompt_id, MAX),
            cp.transfer(db, RITA, prompt_id, RITA),
        ):
            with pytest.raises(NotPermitted):
                await call

    async def test_a_modifier_also_edits(self, db: Any) -> None:
        prompt_id = await _shared(db)
        await cp.edit_prompt(db, MAX, prompt_id, instructions="Changed by Max.")
        found = await cp.get_prompt(db, ADA, prompt_id)
        assert found is not None and found["instructions"] == "Changed by Max."
        for call in (
            cp.move_prompt(db, MAX, prompt_id, None),
            cp.delete_prompt(db, MAX, prompt_id),
            cp.shares(db, MAX, prompt_id),
            cp.share(db, MAX, prompt_id, SAM, READER),
            cp.transfer(db, MAX, prompt_id, MAX),
        ):
            with pytest.raises(NotPermitted):
                await call

    async def test_everyone_share_and_the_highest_role(self, db: Any) -> None:
        prompt_id = await _prompt(db)
        await cp.share(db, ADA, prompt_id, EVERYONE, READER)
        assert await cp.role_of(db, SAM, prompt_id) == READER
        await cp.share(db, ADA, prompt_id, SAM, MODIFIER)
        assert await cp.role_of(db, SAM, prompt_id) == MODIFIER
        await cp.share(db, ADA, prompt_id, EVERYONE, MODIFIER)
        await cp.share(db, ADA, prompt_id, SAM, READER)
        assert await cp.role_of(db, SAM, prompt_id) == MODIFIER
        assert await cp.role_of(db, ADA, prompt_id) == OWNER

    async def test_system_prompts_are_read_by_all_and_changed_by_managers(self, db: Any) -> None:
        with pytest.raises(NotPermitted):
            await cp.create_prompt(db, ADA, "t", "x", system=True)
        with pytest.raises(NotPermitted):
            await cp.create_folder(db, ADA, "Team", system=True)
        prompt_id = await _system_prompt(db)
        assert await cp.role_of(db, SAM, prompt_id) == READER
        assert await cp.role_of(db, SAM, prompt_id, manage_system=True) == OWNER
        found = await cp.get_prompt(db, SAM, prompt_id)
        assert found is not None and found["system"] is True and found["role"] == READER
        for call in (
            cp.edit_prompt(db, SAM, prompt_id, title="x"),
            cp.move_prompt(db, SAM, prompt_id, None),
            cp.delete_prompt(db, SAM, prompt_id),
        ):
            with pytest.raises(NotPermitted):
                await call
        await cp.edit_prompt(db, SAM, prompt_id, title="House style 2", manage_system=True)
        await cp.delete_prompt(db, SAM, prompt_id, manage_system=True)
        assert await cp.get_prompt(db, SAM, prompt_id) is None

    async def test_system_prompts_are_never_shared_or_transferred(self, db: Any) -> None:
        prompt_id = await _system_prompt(db)
        for call in (
            cp.share(db, ADA, prompt_id, RITA, READER, manage_system=True),
            cp.unshare(db, ADA, prompt_id, RITA, manage_system=True),
            cp.shares(db, ADA, prompt_id, manage_system=True),
            cp.transfer(db, ADA, prompt_id, RITA, manage_system=True),
        ):
            with pytest.raises(NotPermitted):
                await call

    async def test_system_and_own_folders_do_not_mix(self, db: Any) -> None:
        system_folder = await cp.create_folder(db, ADA, "Team", system=True, manage_system=True)
        mine = await cp.create_folder(db, ADA, "Mine")
        prompt_id = await _prompt(db)
        with pytest.raises(ValueError):
            await cp.move_prompt(db, ADA, prompt_id, system_folder, manage_system=True)
        with pytest.raises(ValueError):
            await cp.create_prompt(db, ADA, "t", "x", mine, system=True, manage_system=True)
        with pytest.raises(ValueError):
            await cp.move_folder(db, ADA, mine, system_folder, manage_system=True)
        with pytest.raises(NotPermitted):
            await cp.rename_folder(db, ADA, system_folder, "Renamed")
        await cp.rename_folder(db, ADA, system_folder, "Renamed", manage_system=True)


class TestSharing:
    async def test_share_change_and_remove(self, db: Any) -> None:
        prompt_id = await _prompt(db)
        assert (await cp.share(db, ADA, prompt_id, RITA, READER)).outcome == "added"
        assert (await cp.share(db, ADA, prompt_id, RITA, READER)).outcome == "unchanged"
        changed = await cp.share(db, ADA, prompt_id, RITA, MODIFIER)
        assert (changed.outcome, changed.previous_role) == ("changed", READER)
        rows = await cp.shares(db, ADA, prompt_id)
        assert [(r["grantee"], r["role"]) for r in rows] == [(RITA, MODIFIER)]
        assert await cp.owned_shares(db, ADA) == {prompt_id: [(RITA, MODIFIER)]}
        assert await cp.unshare(db, ADA, prompt_id, RITA) is True
        assert await cp.unshare(db, ADA, prompt_id, RITA) is False
        assert await cp.role_of(db, RITA, prompt_id) is None

    async def test_bad_shares(self, db: Any) -> None:
        prompt_id = await _prompt(db)
        with pytest.raises(ValueError):
            await cp.share(db, ADA, prompt_id, RITA, OWNER)
        with pytest.raises(ValueError):
            await cp.share(db, ADA, prompt_id, ADA, READER)
        with pytest.raises(ValueError):
            await cp.share(db, ADA, prompt_id, "", READER)

    async def test_transfer_keeps_the_former_owner_as_a_modifier(self, db: Any) -> None:
        folder = await cp.create_folder(db, ADA, "Reports")
        prompt_id = await _prompt(db, folder=folder)
        await cp.share(db, ADA, prompt_id, RITA, READER)
        with pytest.raises(ValueError):
            await cp.transfer(db, ADA, prompt_id, EVERYONE)
        with pytest.raises(ValueError):
            await cp.transfer(db, ADA, prompt_id, ADA)
        title = await cp.transfer(db, ADA, prompt_id, RITA)
        assert title == "Weekly summary"
        assert await cp.role_of(db, RITA, prompt_id) == OWNER
        assert await cp.role_of(db, ADA, prompt_id) == MODIFIER
        found = await cp.get_prompt(db, RITA, prompt_id)
        assert found is not None and found["folder_id"] is None  # folders stay with Ada
        assert [(r["grantee"], r["role"]) for r in await cp.shares(db, RITA, prompt_id)] == [
            (ADA, MODIFIER)
        ]
        with pytest.raises(NotPermitted):
            await cp.delete_prompt(db, ADA, prompt_id)

    async def test_delete_removes_the_shares(self, db: Any) -> None:
        prompt_id = await _shared(db)
        await cp.delete_prompt(db, ADA, prompt_id)
        assert await cp.role_of(db, RITA, prompt_id) is None
        assert (await cp.visible(db, MAX)).shared == []


class TestFolders:
    async def test_nesting_to_the_depth_limit(self, db: Any) -> None:
        parent: int | None = None
        for level in range(cp.FOLDER_DEPTH_MAX):
            parent = await cp.create_folder(db, ADA, f"Level {level + 1}", parent)
        with pytest.raises(cp.FolderTooDeep):
            await cp.create_folder(db, ADA, "Too deep", parent)

    async def test_names(self, db: Any) -> None:
        reports = await cp.create_folder(db, ADA, "Reports")
        with pytest.raises(cp.FolderNameTaken):
            await cp.create_folder(db, ADA, "reports")
        await cp.create_folder(db, ADA, "Reports", reports)  # another parent
        await cp.create_folder(db, SAM, "Reports")  # another owner
        with pytest.raises(ValueError):
            await cp.create_folder(db, ADA, " ")
        with pytest.raises(ValueError):
            await cp.create_folder(db, ADA, "n" * (cp.FOLDER_NAME_MAX + 1))
        other = await cp.create_folder(db, ADA, "Other")
        with pytest.raises(cp.FolderNameTaken):
            await cp.rename_folder(db, ADA, other, "REPORTS")
        await cp.rename_folder(db, ADA, other, "Notes")

    async def test_move_keeps_the_tree_whole(self, db: Any) -> None:
        a = await cp.create_folder(db, ADA, "A")
        b = await cp.create_folder(db, ADA, "B", a)
        c = await cp.create_folder(db, ADA, "C", b)
        e = await cp.create_folder(db, ADA, "E")
        d = await cp.create_folder(db, ADA, "D", e)
        with pytest.raises(ValueError):
            await cp.move_folder(db, ADA, a, c)  # into its own subtree
        lone = await cp.create_folder(db, ADA, "Lone")
        with pytest.raises(ValueError, match="inside itself"):
            await cp.move_folder(db, ADA, lone, lone)  # within the depth limit
        with pytest.raises(cp.FolderTooDeep):
            await cp.move_folder(db, ADA, b, d)  # E > D > B > C is too deep ...
        await cp.move_folder(db, ADA, c, d)
        await cp.move_folder(db, ADA, b, d)  # ... E > D > B is not
        await cp.move_folder(db, ADA, b, None)
        listing = await cp.visible(db, ADA)
        parents = {f["id"]: f["parent_id"] for f in listing.folders}
        assert parents == {a: None, b: None, c: d, d: e, e: None, lone: None}

    async def test_delete_asks_what_to_do_with_the_contents(self, db: Any) -> None:
        outer = await cp.create_folder(db, ADA, "Outer")
        inner = await cp.create_folder(db, ADA, "Inner", outer)
        kept = await _prompt(db, folder=inner)
        empty = await cp.create_folder(db, ADA, "Empty")
        assert await cp.delete_folder(db, ADA, empty) == []
        with pytest.raises(cp.FolderNotEmpty) as refused:
            await cp.delete_folder(db, ADA, outer)
        assert (refused.value.prompts, refused.value.folders) == (1, 1)
        with pytest.raises(ValueError):
            await cp.delete_folder(db, ADA, outer, "keep")
        # Move: the contents go up to the folder's parent.
        assert await cp.delete_folder(db, ADA, inner, "move") == []
        found = await cp.get_prompt(db, ADA, kept)
        assert found is not None and found["folder_id"] == outer
        # Delete: everything below goes, shares with it.
        await cp.create_folder(db, ADA, "Below", outer)
        await cp.share(db, ADA, kept, RITA, READER)
        assert await cp.delete_folder(db, ADA, outer, "delete") == [kept]
        assert await cp.get_prompt(db, ADA, kept) is None
        assert (await cp.visible(db, ADA)).folders == []
        assert (await cp.visible(db, RITA)).shared == []

    async def test_moving_contents_up_refuses_a_name_clash(self, db: Any) -> None:
        outer = await cp.create_folder(db, ADA, "Outer")
        await cp.create_folder(db, ADA, "Notes")
        await cp.create_folder(db, ADA, "Notes", outer)
        with pytest.raises(cp.FolderNameTaken):
            await cp.delete_folder(db, ADA, outer, "move")
        assert len((await cp.visible(db, ADA)).folders) == 3


class TestListing:
    async def test_each_user_sees_system_their_own_and_shared(self, db: Any) -> None:
        system_id = await _system_prompt(db)
        prompt_id = await _shared(db)
        await cp.share(db, ADA, prompt_id, EVERYONE, READER)
        sam_own = await _prompt(db, owner=SAM)

        ada = await cp.visible(db, ADA)
        assert system_id in {p["id"] for p in ada.system_prompts}
        assert [p["id"] for p in ada.prompts] == [prompt_id]
        assert ada.shared == []  # never one's own prompt
        assert {f["name"] for f in ada.system_folders} == {"Examples"}

        reports = await cp.create_folder(db, ADA, "Reports")
        await cp.move_prompt(db, ADA, prompt_id, reports)
        max_view = await cp.visible(db, MAX)
        assert [(p["id"], p["role"], p["owner_guid"]) for p in max_view.shared] == [
            (prompt_id, MODIFIER, ADA)
        ]
        assert max_view.shared[0]["folder_id"] is None  # Ada's folder stays hers
        sam = await cp.visible(db, SAM)
        assert [p["id"] for p in sam.prompts] == [sam_own]
        assert [(p["id"], p["role"]) for p in sam.shared] == [(prompt_id, READER)]
