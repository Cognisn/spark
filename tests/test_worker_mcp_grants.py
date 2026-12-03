"""Actions run by the worker reach the MCP servers their owner's roles are granted
(question 130), on PostgreSQL with warden's chain.

A request gains ``spark.mcp.<server>`` from the ``mcp.servers`` setting
(:func:`spark.mcp_integration.access.apply_grants`); the worker resolves an action's
owner through warden instead (:class:`spark.scheduler.owners.WardenOwners`), and
before this fix the owner's permissions lacked every such grant, so a scheduled
action was refused each role-granted server while run-now reached it.

Guards under test: the owner's permissions hold the grants of their roles now, by the
same rule a request uses, and no other server's; an owner without the role still gets
nothing; a suspended or deactivated owner still runs nothing; through the worker's own
run, a per-user server is reached as the owner when they are signed in, and the
action runs without it when they are not.

The MCP server is the local stub (tests.mcp_stub_server) and the authorisation server
is synthetic (tests.mcp_oauth_helpers): nothing leaves this machine.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest

from spark.database import autonomous_actions
from spark.identity.permissions import ADMINISTRATOR, POWER_USER
from spark.instance_settings import repository as settings_repository
from spark.mcp_integration.servers import grant_permissions, permission_name
from tests.mcp_oauth_helpers import MemorySecrets, SyntheticAuthServer
from tests.mcp_stub_server import StubServer
from tests.test_scheduler_mcp_oauth import (  # noqa: F401 - fixtures
    _bearers,
    _entry,
    _owner_access,
    _sign_in_as,
    auth,
    routed,
    stub,
)
from tests.test_worker_actions import (  # noqa: F401 - fixtures
    CRON,
    Stack,
    narrow_role,
    no_process_guid,
    server_db,
    server_mode,
    stack,
)

pytestmark = pytest.mark.postgres

DOCS = permission_name("docs")
ADMIN_ONLY = permission_name("admin-only")


async def _store_servers(stack: Stack, entries: list[dict[str, Any]]) -> None:
    await settings_repository.save_instance(stack.db, "mcp.servers", entries, actor="test")


def _servers(stub: StubServer, **docs: Any) -> list[dict[str, Any]]:
    return [
        _entry(stub, "docs", roles=[POWER_USER], **docs),
        _entry(stub, "admin-only", roles=[ADMINISTRATOR]),
    ]


class TestOwnersPermissions:
    async def test_the_owner_holds_the_grants_of_their_roles(
        self, stack: Stack, stub: StubServer
    ) -> None:
        await _store_servers(stack, _servers(stub))
        access = await stack.owners.resolve(stack.guids["power"])
        assert access.refusal is None and access.permissions is not None
        assert DOCS in access.permissions
        assert ADMIN_ONLY not in access.permissions
        # The same rule a request gets from apply_grants.
        mcp = {p for p in access.permissions if p.startswith("spark.mcp.")}
        assert mcp == set(grant_permissions(_servers(stub), access.roles))

    async def test_an_owner_without_the_role_gets_no_server(
        self, stack: Stack, stub: StubServer
    ) -> None:
        await _store_servers(stack, _servers(stub))
        access = await stack.owners.resolve(stack.guids["narrow"])
        assert access.refusal is None and access.permissions is not None
        assert not {p for p in access.permissions if p.startswith("spark.mcp.")}

    @pytest.mark.parametrize("owner", ["suspended", "deactivated"])
    async def test_an_inactive_owner_still_runs_nothing(
        self, stack: Stack, stub: StubServer, owner: str
    ) -> None:
        await _store_servers(stack, _servers(stub))
        access = await stack.owners.resolve(stack.guids[owner])
        assert access.refusal is not None and access.permissions is None

    async def test_the_grants_are_read_at_each_resolve(
        self, stack: Stack, stub: StubServer
    ) -> None:
        await _store_servers(stack, _servers(stub))
        assert DOCS in ((await stack.owners.resolve(stack.guids["power"])).permissions or ())
        await _store_servers(stack, [_entry(stub, "docs", roles=[ADMINISTRATOR])])
        assert DOCS not in ((await stack.owners.resolve(stack.guids["power"])).permissions or ())

    async def test_no_servers_stored_adds_nothing(self, stack: Stack) -> None:
        access = await stack.owners.resolve(stack.guids["power"])
        assert access.permissions is not None
        assert not {p for p in access.permissions if p.startswith("spark.mcp.")}


# -- Through the worker's own run ------------------------------------------------------


def _echo_run(text: str) -> list[dict[str, Any]]:
    return [
        {
            "stop_reason": "tool_use",
            "content": "",
            "content_blocks": [],
            "usage": {"input_tokens": 5, "output_tokens": 5},
            "tool_use": [{"id": "t1", "name": "echo", "input": {"text": text}}],
        },
        {
            "stop_reason": "end_turn",
            "content": "done",
            "usage": {"input_tokens": 3, "output_tokens": 2},
        },
    ]


class _Settings:
    def get(self, key: str, default: Any = None, **_: Any) -> Any:
        return {"conversation.prompt_caching": False}.get(key, default)


class Ctx:
    """The worker's application context: konfig's settings and secrets store."""

    def __init__(self, secrets: MemorySecrets) -> None:
        self.settings = _Settings()
        self.secrets = secrets


@pytest.fixture
def scripted(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Any]]:
    """Each run's model plays :func:`_echo_run` on conduit's stub provider."""
    from spark.scheduler.executor import ActionExecutor
    from tests.model_helpers import ScriptedModels

    made: list[Any] = []

    def _llm(self: Any, model_id: str) -> Any:
        models = ScriptedModels(self._db, {model_id: _echo_run("as-the-owner")})
        made.append(models)
        return models.factory(model_id)

    monkeypatch.setattr(ActionExecutor, "_init_llm", _llm)
    yield made
    for models in made:
        models.close()


async def _run(stack: Stack, secrets: MemorySecrets, owner: str) -> list[Any]:
    from spark.scheduler.runner import ActionRunner

    guid = stack.guids[owner]
    aid = await autonomous_actions.create_action(
        stack.db,
        "nightly",
        "look it up",
        "model-a",
        guid,
        schedule_type="recurring",
        schedule_config=CRON,
    )
    runner = ActionRunner(Ctx(secrets), "worker-test", stack.sync_db, owners=stack.owners)
    await asyncio.to_thread(runner._execute_action, aid, guid)
    return await autonomous_actions.get_action_runs(stack.db, guid, aid)


class TestWorkerRun:
    async def test_a_signed_in_owner_reaches_a_per_user_server_as_themselves(
        self,
        stack: Stack,
        stub: StubServer,
        auth: SyntheticAuthServer,
        routed: None,
        scripted: list[Any],
    ) -> None:
        secrets = MemorySecrets()
        await _store_servers(stack, _servers(stub, sign_in_mode="per_user"))
        owner = stack.guids["power"]
        await asyncio.to_thread(_sign_in_as, secrets, auth, stub, stack.sync_db, owner)
        await asyncio.to_thread(_sign_in_as, secrets, auth, stub, stack.sync_db, "someone-else")
        stub.headers.clear()
        stub.calls.clear()
        runs = await _run(stack, secrets, "power")
        assert [r["status"] for r in runs] == ["completed"], runs
        assert stub.calls == ["as-the-owner"]
        bearers = {b.removeprefix("Bearer ") for b in _bearers(stub)}
        mine = await asyncio.to_thread(_owner_access, stack.sync_db, secrets, owner)
        assert bearers == {mine}

    async def test_an_owner_not_signed_in_runs_without_the_server(
        self,
        stack: Stack,
        stub: StubServer,
        auth: SyntheticAuthServer,
        routed: None,
        scripted: list[Any],
    ) -> None:
        secrets = MemorySecrets()
        await _store_servers(stack, _servers(stub, sign_in_mode="per_user"))
        await asyncio.to_thread(_sign_in_as, secrets, auth, stub, stack.sync_db, "someone-else")
        stub.headers.clear()
        stub.calls.clear()
        runs = await _run(stack, secrets, "power")
        assert [r["status"] for r in runs] == ["completed"], runs
        assert stub.calls == []
        assert not _bearers(stub)

    async def test_an_owner_without_the_role_does_not_reach_the_server(
        self,
        stack: Stack,
        stub: StubServer,
        auth: SyntheticAuthServer,
        routed: None,
        scripted: list[Any],
    ) -> None:
        secrets = MemorySecrets()
        # The narrow role holds spark.actions but is not among docs' roles.
        await _store_servers(
            stack, [_entry(stub, "docs", roles=[POWER_USER], sign_in_mode="per_user")]
        )
        owner = stack.guids["narrow"]
        await asyncio.to_thread(_sign_in_as, secrets, auth, stub, stack.sync_db, owner)
        stub.calls.clear()
        runs = await _run(stack, secrets, "narrow")
        assert stub.calls == []
        assert [r["status"] for r in runs] == ["completed"], runs
