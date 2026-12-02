"""The per-user MCP token repository on SQLite and PostgreSQL.

Guards under test: a user reads and writes only their own row; a replacement takes
effect only on the version read (compare-and-swap) and never recreates a removed
row; one holder at a time has the refresh lease, which lapses; a server's removal
takes every person's row; pending sign-ins are claimed only while open and unexpired.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from spark.database import mcp_tokens as repo

pytestmark = pytest.mark.asyncio


def _sealed(tag: str) -> dict[str, Any]:
    return {
        "key_id": "k1",
        "nonce": f"n-{tag}",
        "ciphertext": f"c-{tag}",
        "expires_at": None,
    }


def _at(seconds: float) -> str:
    return repo.stamp(datetime(2026, 12, 3, tzinfo=UTC) + timedelta(seconds=seconds))


class TestScoping:
    async def test_each_user_sees_only_their_own(self, spark_db: Any) -> None:
        await repo.put_tokens(spark_db, "ada", "docs", **_sealed("ada"))
        await repo.put_tokens(spark_db, "bob", "docs", **_sealed("bob"))
        ada = await repo.get_tokens(spark_db, "ada", "docs")
        bob = await repo.get_tokens(spark_db, "bob", "docs")
        assert ada is not None and ada.ciphertext == "c-ada"
        assert bob is not None and bob.ciphertext == "c-bob"
        assert await repo.get_tokens(spark_db, "cy", "docs") is None
        assert [s.server_name for s in await repo.user_sign_ins(spark_db, "ada")] == ["docs"]
        assert await repo.user_sign_ins(spark_db, "cy") == []

    async def test_a_delete_takes_only_that_users_row(self, spark_db: Any) -> None:
        await repo.put_tokens(spark_db, "ada", "docs", **_sealed("ada"))
        await repo.put_tokens(spark_db, "bob", "docs", **_sealed("bob"))
        assert await repo.delete_tokens(spark_db, "ada", "docs")
        assert await repo.get_tokens(spark_db, "ada", "docs") is None
        assert await repo.get_tokens(spark_db, "bob", "docs") is not None

    async def test_a_repr_holds_no_sealed_value(self, spark_db: Any) -> None:
        await repo.put_tokens(spark_db, "ada", "docs", **_sealed("secret"))
        row = await repo.get_tokens(spark_db, "ada", "docs")
        assert "c-secret" not in repr(row) and "n-secret" not in repr(row)


class TestVersions:
    async def test_a_new_sign_in_replaces_and_bumps(self, spark_db: Any) -> None:
        assert await repo.put_tokens(spark_db, "ada", "docs", **_sealed("1")) == 1
        assert await repo.put_tokens(spark_db, "ada", "docs", **_sealed("2")) == 2
        row = await repo.get_tokens(spark_db, "ada", "docs")
        assert row is not None and row.ciphertext == "c-2"

    async def test_replace_needs_the_version_read(self, spark_db: Any) -> None:
        await repo.put_tokens(spark_db, "ada", "docs", **_sealed("1"))
        assert (
            await repo.replace_tokens(spark_db, "ada", "docs", expected_version=1, **_sealed("2"))
            == 2
        )
        assert (
            await repo.replace_tokens(spark_db, "ada", "docs", expected_version=1, **_sealed("3"))
            is None
        )
        row = await repo.get_tokens(spark_db, "ada", "docs")
        assert row is not None and row.ciphertext == "c-2"

    async def test_replace_never_recreates_a_removed_row(self, spark_db: Any) -> None:
        await repo.put_tokens(spark_db, "ada", "docs", **_sealed("1"))
        await repo.delete_tokens(spark_db, "ada", "docs")
        assert (
            await repo.replace_tokens(spark_db, "ada", "docs", expected_version=1, **_sealed("2"))
            is None
        )
        assert await repo.get_tokens(spark_db, "ada", "docs") is None

    async def test_replace_cannot_reach_another_user(self, spark_db: Any) -> None:
        await repo.put_tokens(spark_db, "bob", "docs", **_sealed("bob"))
        assert (
            await repo.replace_tokens(spark_db, "ada", "docs", expected_version=1, **_sealed("x"))
            is None
        )
        row = await repo.get_tokens(spark_db, "bob", "docs")
        assert row is not None and row.ciphertext == "c-bob"

    async def test_a_versioned_delete_spares_a_newer_row(self, spark_db: Any) -> None:
        await repo.put_tokens(spark_db, "ada", "docs", **_sealed("1"))
        await repo.put_tokens(spark_db, "ada", "docs", **_sealed("2"))
        assert not await repo.delete_tokens(spark_db, "ada", "docs", version=1)
        assert await repo.get_tokens(spark_db, "ada", "docs") is not None


class TestLease:
    async def test_one_holder_at_a_time(self, spark_db: Any) -> None:
        await repo.put_tokens(spark_db, "ada", "docs", **_sealed("1"))
        args = {"version": 1, "until": _at(30), "now": _at(0)}
        assert await repo.take_lease(spark_db, "ada", "docs", holder="r1", **args)
        assert not await repo.take_lease(spark_db, "ada", "docs", holder="r2", **args)
        assert await repo.take_lease(spark_db, "ada", "docs", holder="r1", **args)

    async def test_a_lapsed_lease_can_be_taken(self, spark_db: Any) -> None:
        await repo.put_tokens(spark_db, "ada", "docs", **_sealed("1"))
        assert await repo.take_lease(
            spark_db, "ada", "docs", version=1, holder="r1", until=_at(30), now=_at(0)
        )
        assert await repo.take_lease(
            spark_db, "ada", "docs", version=1, holder="r2", until=_at(90), now=_at(60)
        )

    async def test_no_lease_on_a_version_moved_on(self, spark_db: Any) -> None:
        await repo.put_tokens(spark_db, "ada", "docs", **_sealed("1"))
        await repo.put_tokens(spark_db, "ada", "docs", **_sealed("2"))
        assert not await repo.take_lease(
            spark_db, "ada", "docs", version=1, holder="r1", until=_at(30), now=_at(0)
        )

    async def test_a_write_clears_the_lease(self, spark_db: Any) -> None:
        await repo.put_tokens(spark_db, "ada", "docs", **_sealed("1"))
        await repo.take_lease(
            spark_db, "ada", "docs", version=1, holder="r1", until=_at(30), now=_at(0)
        )
        await repo.replace_tokens(spark_db, "ada", "docs", expected_version=1, **_sealed("2"))
        row = await repo.get_tokens(spark_db, "ada", "docs")
        assert row is not None and row.refresh_lease_holder is None

    async def test_release_only_by_its_holder(self, spark_db: Any) -> None:
        await repo.put_tokens(spark_db, "ada", "docs", **_sealed("1"))
        await repo.take_lease(
            spark_db, "ada", "docs", version=1, holder="r1", until=_at(30), now=_at(0)
        )
        await repo.release_lease(spark_db, "ada", "docs", holder="r2")
        row = await repo.get_tokens(spark_db, "ada", "docs")
        assert row is not None and row.refresh_lease_holder == "r1"
        await repo.release_lease(spark_db, "ada", "docs", holder="r1")
        row = await repo.get_tokens(spark_db, "ada", "docs")
        assert row is not None and row.refresh_lease_holder is None


class TestMaintenance:
    async def test_a_servers_removal_takes_everyones_row(self, spark_db: Any) -> None:
        for user in ("ada", "bob"):
            await repo.put_tokens(spark_db, user, "docs", **_sealed(user))
        await repo.put_tokens(spark_db, "ada", "search", **_sealed("s"))
        assert await repo.delete_server_tokens(spark_db, "docs") == ["ada", "bob"]
        assert await repo.list_token_owners(spark_db) == [("search", "ada")]

    async def test_a_users_rows_go_together(self, spark_db: Any) -> None:
        await repo.put_tokens(spark_db, "ada", "docs", **_sealed("d"))
        await repo.put_tokens(spark_db, "ada", "search", **_sealed("s"))
        await repo.put_tokens(spark_db, "bob", "docs", **_sealed("b"))
        assert await repo.delete_user_tokens(spark_db, "ada") == ["docs", "search"]
        assert await repo.list_token_owners(spark_db) == [("docs", "bob")]

    async def test_server_sign_ins_carry_no_sealed_value(self, spark_db: Any) -> None:
        await repo.put_tokens(spark_db, "ada", "docs", **_sealed("x"))
        await repo.touch_tokens(spark_db, "ada", "docs", now=_at(5))
        listed = await repo.server_sign_ins(spark_db, "docs")
        assert [s.user_guid for s in listed] == ["ada"]
        assert listed[0].last_used_at == _at(5)
        assert "c-x" not in repr(listed)
        assert await repo.key_ids(spark_db) == {"k1"}


class TestPending:
    async def test_claimed_while_open_and_unexpired(self, spark_db: Any) -> None:
        await repo.put_pending(
            spark_db,
            "ada",
            "docs",
            binding="b1",
            replica="r1",
            expires_at=_at(600),
            now=_at(0),
        )
        found = await repo.claim_pending(spark_db, "b1", now=_at(10))
        assert found is not None and found.user_guid == "ada" and found.replica == "r1"
        assert await repo.claim_pending(spark_db, "b1", now=_at(601)) is None
        assert await repo.claim_pending(spark_db, "other", now=_at(10)) is None
        await repo.finish_pending(spark_db, "b1", outcome="signed_in", reason=None)
        assert await repo.claim_pending(spark_db, "b1", now=_at(10)) is None
        done = await repo.get_pending(spark_db, "b1")
        assert done is not None and done.outcome == "signed_in"

    async def test_a_new_sign_in_replaces_the_users_earlier_one(self, spark_db: Any) -> None:
        for binding in ("b1", "b2"):
            await repo.put_pending(
                spark_db,
                "ada",
                "docs",
                binding=binding,
                replica="r1",
                expires_at=_at(600),
                now=_at(0),
            )
        await repo.put_pending(
            spark_db,
            "bob",
            "docs",
            binding="b3",
            replica="r1",
            expires_at=_at(600),
            now=_at(0),
        )
        assert await repo.get_pending(spark_db, "b1") is None
        assert await repo.get_pending(spark_db, "b2") is not None
        assert await repo.get_pending(spark_db, "b3") is not None
        await repo.delete_pending(spark_db, "b2")
        assert await repo.get_pending(spark_db, "b2") is None
