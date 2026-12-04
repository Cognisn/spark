"""User skills and their shares in the repositories (SC7 to SC9). Each test runs on SQLite
and (marked postgres) PostgreSQL.

Ada owns a skill; Rita is given it read-only, Max as a modifier, and Sam is a stranger.
Every refusal here was mutation-checked: weakening the role it rests on makes a test fail.
"""

from __future__ import annotations

from typing import Any

import pytest

from spark.database import skill_shares
from spark.database import skills as skills_db
from spark.database.skill_shares import (
    EVERYONE,
    MODIFIER,
    OWNER,
    READER,
    SkillNameTaken,
    SkillNotFound,
    SkillNotPermitted,
)

ADA, RITA, MAX, SAM = "ada-guid", "rita-guid", "max-guid", "sam-guid"
SKILL_MD = b"---\nname: report-writer\ndescription: Write a synthetic report.\n---\n\nSteps.\n"
TEMPLATE = b"PK\x03\x04\x00\x00binary template"


@pytest.fixture()
def db(spark_db: Any) -> Any:
    return spark_db


async def _skill(db: Any, owner: str = ADA, name: str = "report-writer") -> int:
    md = SKILL_MD.replace(b"report-writer", name.encode())
    return await skills_db.create_user_skill(
        db,
        owner,
        name,
        "Write a synthetic report.",
        None,
        {"SKILL.md": md, "t.docx": TEMPLATE},
    )


async def _shared(db: Any) -> int:
    skill_id = await _skill(db)
    await skill_shares.share(db, ADA, skill_id, RITA, READER)
    await skill_shares.share(db, ADA, skill_id, MAX, MODIFIER)
    return skill_id


class TestStore:
    async def test_files_round_trip_as_bytes(self, db: Any) -> None:
        skill_id = await _skill(db)
        files = await skills_db.user_skill_files(db, ADA, skill_id)
        assert files == {"SKILL.md": SKILL_MD, "t.docx": TEMPLATE}
        skill = await skills_db.get_user_skill(db, ADA, skill_id)
        assert skill is not None and skill["role"] == OWNER and skill["revision"] == 1
        assert skill["total_bytes"] == len(SKILL_MD) + len(TEMPLATE)

    async def test_name_is_unique_per_owner_only(self, db: Any) -> None:
        await _skill(db)
        with pytest.raises(SkillNameTaken):
            await _skill(db)
        assert await _skill(db, owner=SAM) > 0

    async def test_limits(self, db: Any) -> None:
        big = b"x" * (skills_db.FILE_MAX + 1)
        with pytest.raises(skills_db.SkillTooLarge):
            await skills_db.create_user_skill(
                db, ADA, "big-one", "d", None, {"SKILL.md": SKILL_MD, "big.bin": big}
            )
        skill_id = await _skill(db)
        nearly = b"x" * skills_db.FILE_MAX
        await skills_db.put_user_skill_file(db, ADA, skill_id, "a.bin", nearly)
        with pytest.raises(skills_db.SkillTooLarge):
            await skills_db.put_user_skill_file(db, ADA, skill_id, "b.bin", nearly)

    async def test_content_changes_raise_the_revision(self, db: Any) -> None:
        skill_id = await _shared(db)
        assert await skills_db.put_user_skill_file(db, MAX, skill_id, "notes.md", b"n") == 2
        assert await skills_db.delete_user_skill_file(db, MAX, skill_id, "notes.md") is True
        files = {"SKILL.md": SKILL_MD}
        assert await skills_db.replace_user_skill(db, ADA, skill_id, "d2", "2", files) == 4
        skill = await skills_db.get_user_skill(db, ADA, skill_id)
        assert skill is not None and skill["description"] == "d2" and skill["version"] == "2"
        assert await skills_db.user_skill_files(db, ADA, skill_id) == files

    async def test_skill_md_only_changes_with_the_instructions(self, db: Any) -> None:
        skill_id = await _skill(db)
        with pytest.raises(ValueError):
            await skills_db.put_user_skill_file(db, ADA, skill_id, "SKILL.md", b"x")
        with pytest.raises(ValueError):
            await skills_db.delete_user_skill_file(db, ADA, skill_id, "SKILL.md")


class TestScoping:
    async def test_a_stranger_sees_nothing(self, db: Any) -> None:
        skill_id = await _shared(db)
        assert await skills_db.visible_user_skills(db, SAM) == []
        assert await skills_db.get_user_skill(db, SAM, skill_id) is None
        assert await skill_shares.role_of(db, SAM, skill_id) is None
        for call in (
            skills_db.user_skill_files(db, SAM, skill_id),
            skills_db.put_user_skill_file(db, SAM, skill_id, "x.md", b"x"),
            skills_db.delete_user_skill_file(db, SAM, skill_id, "t.docx"),
            skills_db.replace_user_skill(db, SAM, skill_id, "d", None, {"SKILL.md": SKILL_MD}),
            skills_db.delete_user_skill(db, SAM, skill_id),
            skill_shares.shares(db, SAM, skill_id),
            skill_shares.share(db, SAM, skill_id, SAM, MODIFIER),
            skill_shares.unshare(db, SAM, skill_id, RITA),
            skill_shares.transfer(db, SAM, skill_id, SAM),
        ):
            with pytest.raises(SkillNotFound):
                await call
        assert len(await skills_db.user_skill_files(db, ADA, skill_id)) == 2

    async def test_an_empty_guid_sees_nothing_even_when_shared_with_everyone(self, db: Any) -> None:
        skill_id = await _skill(db)
        await skill_shares.share(db, ADA, skill_id, EVERYONE, READER)
        assert await skills_db.visible_user_skills(db, "") == []
        assert await skill_shares.role_of(db, "", skill_id) is None

    async def test_each_sees_their_role(self, db: Any) -> None:
        skill_id = await _shared(db)
        roles = {
            who: [s["role"] for s in await skills_db.visible_user_skills(db, who)]
            for who in (ADA, RITA, MAX, SAM)
        }
        assert roles == {ADA: [OWNER], RITA: [READER], MAX: [MODIFIER], SAM: []}
        assert (await skills_db.get_user_skill(db, MAX, skill_id) or {})["role"] == MODIFIER

    async def test_everyone_and_a_personal_share_take_the_higher_role(self, db: Any) -> None:
        skill_id = await _skill(db)
        await skill_shares.share(db, ADA, skill_id, EVERYONE, READER)
        assert await skill_shares.role_of(db, SAM, skill_id) == READER
        await skill_shares.share(db, ADA, skill_id, SAM, MODIFIER)
        assert await skill_shares.role_of(db, SAM, skill_id) == MODIFIER
        assert [s["role"] for s in await skills_db.visible_user_skills(db, SAM)] == [MODIFIER]
        await skill_shares.share(db, ADA, skill_id, EVERYONE, MODIFIER)
        await skill_shares.share(db, ADA, skill_id, SAM, READER)
        assert await skill_shares.role_of(db, SAM, skill_id) == MODIFIER

    async def test_own_skills_come_first(self, db: Any) -> None:
        theirs = await _skill(db, owner=SAM, name="alpha-skill")
        await skill_shares.share(db, SAM, theirs, ADA, READER)
        mine = await _skill(db, name="zulu-skill")
        assert [s["id"] for s in await skills_db.visible_user_skills(db, ADA)] == [
            mine,
            theirs,
        ]


class TestRights:
    async def test_a_reader_reads_only(self, db: Any) -> None:
        skill_id = await _shared(db)
        assert "SKILL.md" in await skills_db.user_skill_files(db, RITA, skill_id)
        for call in (
            skills_db.put_user_skill_file(db, RITA, skill_id, "x.md", b"x"),
            skills_db.delete_user_skill_file(db, RITA, skill_id, "t.docx"),
            skills_db.replace_user_skill(db, RITA, skill_id, "d", None, {"SKILL.md": SKILL_MD}),
            skills_db.delete_user_skill(db, RITA, skill_id),
            skill_shares.shares(db, RITA, skill_id),
            skill_shares.share(db, RITA, skill_id, SAM, READER),
            skill_shares.unshare(db, RITA, skill_id, MAX),
            skill_shares.transfer(db, RITA, skill_id, RITA),
        ):
            with pytest.raises(SkillNotPermitted):
                await call

    async def test_a_modifier_changes_content_but_not_shares(self, db: Any) -> None:
        skill_id = await _shared(db)
        await skills_db.put_user_skill_file(db, MAX, skill_id, "x.md", b"x")
        for call in (
            skills_db.delete_user_skill(db, MAX, skill_id),
            skill_shares.shares(db, MAX, skill_id),
            skill_shares.share(db, MAX, skill_id, SAM, READER),
            skill_shares.unshare(db, MAX, skill_id, RITA),
            skill_shares.transfer(db, MAX, skill_id, MAX),
        ):
            with pytest.raises(SkillNotPermitted):
                await call

    async def test_the_owner_shares_changes_and_removes(self, db: Any) -> None:
        skill_id = await _skill(db)
        assert (await skill_shares.share(db, ADA, skill_id, RITA, READER)).outcome == "added"
        again = await skill_shares.share(db, ADA, skill_id, RITA, READER)
        assert again.outcome == "unchanged"
        changed = await skill_shares.share(db, ADA, skill_id, RITA, MODIFIER)
        assert (changed.outcome, changed.previous_role) == ("changed", READER)
        await skill_shares.share(db, ADA, skill_id, EVERYONE, READER)
        rows = await skill_shares.shares(db, ADA, skill_id)
        assert [(r["grantee"], r["role"]) for r in rows] == [
            (EVERYONE, READER),
            (RITA, MODIFIER),
        ]
        assert await skill_shares.unshare(db, ADA, skill_id, RITA) is True
        assert await skill_shares.unshare(db, ADA, skill_id, RITA) is False
        assert await skill_shares.role_of(db, RITA, skill_id) == READER  # everyone's

    async def test_share_refuses_a_bad_role_and_the_owner(self, db: Any) -> None:
        skill_id = await _skill(db)
        with pytest.raises(ValueError):
            await skill_shares.share(db, ADA, skill_id, RITA, OWNER)
        with pytest.raises(ValueError):
            await skill_shares.share(db, ADA, skill_id, ADA, READER)

    async def test_the_owner_deletes_files_and_shares_with_it(self, db: Any) -> None:
        skill_id = await _shared(db)
        assert await skills_db.delete_user_skill(db, ADA, skill_id) == "report-writer"
        assert await skills_db.visible_user_skills(db, RITA) == []
        assert await db.fetch_value("SELECT COUNT(*) FROM user_skill_files") == 0
        assert await db.fetch_value("SELECT COUNT(*) FROM skill_shares") == 0


class TestTransfer:
    async def test_the_new_owner_takes_over_and_the_former_owner_keeps_modifier(
        self, db: Any
    ) -> None:
        skill_id = await _shared(db)
        assert await skill_shares.transfer(db, ADA, skill_id, RITA) == "report-writer"
        assert await skill_shares.role_of(db, RITA, skill_id) == OWNER
        assert await skill_shares.role_of(db, ADA, skill_id) == MODIFIER
        assert await skill_shares.role_of(db, MAX, skill_id) == MODIFIER
        grantees = {r["grantee"] for r in await skill_shares.shares(db, RITA, skill_id)}
        assert grantees == {ADA, MAX}  # Rita's own reader share went
        with pytest.raises(SkillNotPermitted):
            await skill_shares.share(db, ADA, skill_id, SAM, READER)
        assert await skill_shares.unshare(db, RITA, skill_id, ADA) is True
        assert await skill_shares.role_of(db, ADA, skill_id) is None

    async def test_refused_when_the_new_owner_has_that_name(self, db: Any) -> None:
        skill_id = await _skill(db)
        await _skill(db, owner=RITA)
        with pytest.raises(SkillNameTaken):
            await skill_shares.transfer(db, ADA, skill_id, RITA)
        assert await skill_shares.role_of(db, ADA, skill_id) == OWNER

    async def test_refused_to_everyone_or_oneself(self, db: Any) -> None:
        skill_id = await _skill(db)
        for target in (EVERYONE, ADA, ""):
            with pytest.raises(ValueError):
                await skill_shares.transfer(db, ADA, skill_id, target)
