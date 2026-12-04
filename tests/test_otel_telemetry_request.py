"""A request through the real app survives fastapi's native telemetry path.

fastapi 0.165.1 calls ``opentelemetry._logs.get_logger`` on every request; with
opentelemetry-api 1.46.0 that call raised ``TypeError`` and every request answered
HTTP 500 (fault found after the wave 57 gate). ``pyproject.toml`` constrains
opentelemetry-api below 1.46 until fastapi or opentelemetry fixes it. This test runs a
plain request with the telemetry path as it runs by default, so a resolver that moves
back to a faulty pair fails here and not in a fresh image.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from konfig.settings.settings import Settings

import spark
from spark import mode
from spark.mode import DatabaseSettings, Mode, RuntimeSettings
from spark.web.server import create_app
from tests.test_instance_settings_web import MemorySecrets


class _Ctx:
    def __init__(self) -> None:
        self.settings = Settings(defaults={"interface": {"session_timeout_minutes": 60}})
        self.secrets = MemorySecrets()


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    yield
    mode.reset()


def test_a_plain_request_through_the_app_answers_200(sqlite_settings: DatabaseSettings) -> None:
    mode.configure(RuntimeSettings(Mode.PERSONAL, sqlite_settings))
    app: Any = create_app(_Ctx())
    # raise_server_exceptions stays on, so the telemetry TypeError surfaces in full.
    resp = TestClient(app).get("/health")
    assert resp.status_code == 200
    assert resp.json()["version"] == spark.__version__
