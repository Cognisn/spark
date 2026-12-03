"""The managed connection lock in the repositories and the store (MP14), on both engines.

Only the deployment (``spark bootstrap``, ``deployment=True``) sets the managed flag,
changes a managed connection's kind, settings or residency, or deletes it. Its name
and enabled state stay with client administrators. Unmanaged connections are
unaffected.
"""

from __future__ import annotations

from typing import Any

import pytest

from spark.connections.model import Connection, residency_from_record
from spark.connections.store import DatabaseConnectionStore
from spark.database import connections as repo

pytestmark = pytest.mark.asyncio

SETTINGS = {
    "kind": "bedrock",
    "region": "ap-southeast-2",
    "auth": {"mode": "credential_chain"},
}
RESIDENCY = {"scopes": ["in_region", "local"], "regions": ["ap-southeast-2"]}


def _row(**changes: Any) -> repo.ConnectionRow:
    fields: dict[str, Any] = {
        "id": "aws-bedrock",
        "name": "Bedrock",
        "kind": "bedrock",
        "settings": dict(SETTINGS),
        "residency": dict(RESIDENCY),
        "enabled": True,
        "managed": True,
    }
    fields.update(changes)
    return repo.ConnectionRow(**fields)


async def _managed(db: Any) -> None:
    await repo.save_connection(db, _row(), deployment=True)


class TestFlag:
    async def test_the_deployment_sets_the_flag(self, spark_db: Any) -> None:
        await _managed(spark_db)
        stored = await repo.get_connection(spark_db, "aws-bedrock")
        assert stored is not None and stored.managed is True
        assert [c.managed for c in await repo.list_connections(spark_db)] == [True]

    async def test_any_other_writer_cannot_set_it(self, spark_db: Any) -> None:
        await repo.save_connection(spark_db, _row(id="other"))
        stored = await repo.get_connection(spark_db, "other")
        assert stored is not None and stored.managed is False

    async def test_any_other_writer_cannot_clear_it(self, spark_db: Any) -> None:
        await _managed(spark_db)
        await repo.save_connection(spark_db, _row(managed=False, name="Renamed"))
        stored = await repo.get_connection(spark_db, "aws-bedrock")
        assert stored is not None and stored.managed is True and stored.name == "Renamed"

    async def test_the_deployment_can_clear_it(self, spark_db: Any) -> None:
        await _managed(spark_db)
        await repo.save_connection(spark_db, _row(managed=False), deployment=True)
        stored = await repo.get_connection(spark_db, "aws-bedrock")
        assert stored is not None and stored.managed is False


class TestLock:
    @pytest.mark.parametrize(
        "changes",
        [
            {"settings": {**SETTINGS, "region": "us-east-1"}},
            {"settings": {**SETTINGS, "auth": {"mode": "profile", "profile": "x"}}},
            {
                "settings": {
                    **SETTINGS,
                    "processing": {"regions": ["ap-southeast-2"], "allow_global": True},
                }
            },
            {"residency": {"scopes": ["global"], "regions": None}},
            {
                "kind": "bedrock_mantle",
                "settings": {**SETTINGS, "kind": "bedrock_mantle"},
            },
        ],
        ids=["region", "credentials", "processing", "residency", "kind"],
    )
    async def test_a_locked_field_is_refused(self, spark_db: Any, changes: Any) -> None:
        await _managed(spark_db)
        with pytest.raises(repo.ManagedConnectionLocked, match="managed by your provider"):
            await repo.save_connection(spark_db, _row(**changes))
        stored = await repo.get_connection(spark_db, "aws-bedrock")
        assert stored == _row()

    async def test_name_and_enabled_stay_with_administrators(self, spark_db: Any) -> None:
        await _managed(spark_db)
        await repo.save_connection(spark_db, _row(name="Ours", enabled=False))
        stored = await repo.get_connection(spark_db, "aws-bedrock")
        assert stored == _row(name="Ours", enabled=False)

    async def test_the_deployment_changes_locked_fields(self, spark_db: Any) -> None:
        await _managed(spark_db)
        changed = _row(settings={**SETTINGS, "region": "ap-southeast-4"})
        await repo.save_connection(spark_db, changed, deployment=True)
        assert await repo.get_connection(spark_db, "aws-bedrock") == changed

    async def test_deletion_is_refused(self, spark_db: Any) -> None:
        await _managed(spark_db)
        with pytest.raises(repo.ManagedConnectionLocked):
            await repo.delete_connection(spark_db, "aws-bedrock")
        assert await repo.get_connection(spark_db, "aws-bedrock") is not None

    async def test_the_deployment_may_delete(self, spark_db: Any) -> None:
        await _managed(spark_db)
        assert await repo.delete_connection(spark_db, "aws-bedrock", deployment=True)

    async def test_an_unmanaged_connection_is_unchanged(self, spark_db: Any) -> None:
        await repo.save_connection(spark_db, _row(managed=False))
        moved = _row(managed=False, settings={**SETTINGS, "region": "us-east-1"})
        await repo.save_connection(spark_db, moved)
        assert await repo.get_connection(spark_db, "aws-bedrock") == moved
        assert await repo.delete_connection(spark_db, "aws-bedrock")


class TestStore:
    async def test_the_store_reads_the_flag_and_keeps_the_lock(self, spark_db: Any) -> None:
        await _managed(spark_db)
        store = DatabaseConnectionStore(spark_db)
        found = await store.get_connection("aws-bedrock")
        assert found is not None and found.managed is True
        moved = Connection(
            found.id,
            found.name,
            {**SETTINGS, "region": "us-east-1"},
            found.residency,
            found.enabled,
        )
        with pytest.raises(repo.ManagedConnectionLocked):
            await store.save_connection(moved)
        with pytest.raises(repo.ManagedConnectionLocked):
            await store.delete_connection("aws-bedrock")

    async def test_the_store_saves_for_the_deployment(self, spark_db: Any) -> None:
        store = DatabaseConnectionStore(spark_db)
        connection = Connection(
            "aws-bedrock",
            "Bedrock",
            SETTINGS,
            residency_from_record(RESIDENCY),
            True,
            managed=True,
        )
        await store.save_connection(connection, deployment=True)
        found = await store.get_connection("aws-bedrock")
        assert found is not None and found.managed is True
        assert [c.managed for c in await store.list_connections()] == [True]
