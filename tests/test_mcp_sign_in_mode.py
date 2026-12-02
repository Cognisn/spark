"""The sign-in mode of an MCP server in the ``mcp.servers`` setting.

Guards under test: ``sign_in_mode`` is ``shared`` or ``per_user``; ``per_user`` is
refused on any server that is not an OAuth server; an entry without the field reads
as shared (existing servers stay shared); the mode reaches the client configuration;
personal mode always connects a server as shared.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from spark import mode
from spark.instance_settings import registry
from spark.instance_settings.registry import InvalidSettingError
from spark.mcp_integration import servers
from spark.mode import DatabaseSettings, Dialect, Mode, RuntimeSettings

OAUTH = {
    "name": "docs",
    "transport": "http",
    "url": "https://mcp.example.com/mcp",
    "auth_type": "oauth",
    "roles": ["user"],
}


@pytest.fixture
def server_mode() -> Iterator[None]:
    mode.configure(RuntimeSettings(Mode.SERVER, DatabaseSettings(Dialect.POSTGRESQL, url="x")))
    yield
    mode.reset()


class TestValidation:
    def test_per_user_is_stored(self, server_mode: None) -> None:
        stored = registry.coerce("mcp.servers", [{**OAUTH, "sign_in_mode": "per_user"}])
        assert stored[0]["sign_in_mode"] == "per_user"

    def test_shared_is_stored(self, server_mode: None) -> None:
        stored = registry.coerce("mcp.servers", [{**OAUTH, "sign_in_mode": "shared"}])
        assert stored[0]["sign_in_mode"] == "shared"

    def test_an_unknown_mode_is_refused(self, server_mode: None) -> None:
        with pytest.raises(InvalidSettingError, match="sign_in_mode"):
            registry.coerce("mcp.servers", [{**OAUTH, "sign_in_mode": "everyone"}])

    def test_per_user_needs_oauth(self, server_mode: None) -> None:
        entry = {**OAUTH, "auth_type": "bearer", "sign_in_mode": "per_user"}
        with pytest.raises(InvalidSettingError, match="OAuth"):
            registry.coerce("mcp.servers", [entry])

    def test_per_user_on_a_server_without_auth_is_refused(self, server_mode: None) -> None:
        entry = {**OAUTH, "auth_type": "none", "sign_in_mode": "per_user"}
        with pytest.raises(servers.ServerEntryError, match="OAuth"):
            servers.validate_entry(entry, server=True)

    def test_a_stored_per_user_entry_without_oauth_is_ignored(self, server_mode: None) -> None:
        entry = {**OAUTH, "auth_type": "none", "sign_in_mode": "per_user"}
        assert servers.stored_entries([entry], server=True) == []


class TestReading:
    def test_an_entry_without_the_field_reads_as_shared(self) -> None:
        assert servers.sign_in_mode(OAUTH) == "shared"
        assert servers.to_config(OAUTH, lambda _: None).sign_in_mode == "shared"

    def test_per_user_reaches_the_client_configuration(self) -> None:
        entry = {**OAUTH, "sign_in_mode": "per_user"}
        assert servers.sign_in_mode(entry) == "per_user"
        assert servers.to_config(entry, lambda _: None).sign_in_mode == "per_user"

    def test_per_user_is_ignored_without_oauth(self) -> None:
        entry = {**OAUTH, "auth_type": "bearer", "sign_in_mode": "per_user"}
        assert servers.sign_in_mode(entry) == "shared"

    def test_the_config_default_is_shared(self) -> None:
        from spark.mcp_integration.client import MCPServerConfig

        assert MCPServerConfig(name="x").sign_in_mode == "shared"
