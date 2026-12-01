"""The collection hook in ``tests/conftest.py`` that gives PostgreSQL tests a longer timeout.

The suite's default is 60 s (``--timeout=60``); every PostgreSQL test (marked ``postgres``
or parametrised onto ``postgresql``) is given ``POSTGRES_TEST_TIMEOUT_S`` unless it already
asks for longer. The real hook is loaded from ``tests/conftest.py`` into a small project
collected in process, so the tests read what the hook decided without running anything.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

pytest_plugins = ["pytester"]

_CONFTEST = Path(__file__).parent / "conftest.py"

_PLUGIN = """
import importlib.util
import pytest

_spec = importlib.util.spec_from_file_location("spark_tests_conftest", {path!r})
_real = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_real)

pytest_collection_modifyitems = _real.pytest_collection_modifyitems


def pytest_configure(config):
    config.addinivalue_line("markers", "postgres: needs PostgreSQL")
    config.addinivalue_line("markers", "timeout(timeout): per-test timeout")
"""

_TESTS = """
import pytest


@pytest.fixture(params=["sqlite", pytest.param("postgresql", marks=pytest.mark.postgres)])
def db(request):
    return request.param


@pytest.fixture(params=["a", "postgresql"])
def unmarked_param(request):
    return request.param


def test_plain():
    pass


@pytest.mark.postgres
def test_marked():
    pass


def test_parametrised(db):
    pass


@pytest.mark.postgres
@pytest.mark.timeout(900)
def test_marked_with_a_longer_timeout():
    pass


@pytest.mark.postgres
@pytest.mark.timeout(timeout=1200)
def test_marked_with_a_longer_keyword_timeout():
    pass


@pytest.mark.postgres
@pytest.mark.timeout(120)
def test_marked_with_a_shorter_timeout():
    pass


@pytest.mark.timeout(300)
def test_not_postgres_with_its_own_timeout():
    pass


@pytest.mark.postgres
class TestGroup:
    def test_inside_a_marked_class(self):
        pass


def test_a_parameter_named_postgresql_without_the_mark(unmarked_param):
    pass
"""


def _timeout_of(item: pytest.Item) -> float | None:
    mark = item.get_closest_marker("timeout")
    if mark is None:
        return None
    return float(mark.args[0] if mark.args else mark.kwargs["timeout"])


def _timeouts(pytester: pytest.Pytester) -> dict[str, float | None]:
    pytester.makeconftest(_PLUGIN.format(path=str(_CONFTEST)))
    pytester.makepyfile(test_sample=_TESTS)
    items, _ = pytester.inline_genitems()
    return {item.name: _timeout_of(item) for item in items}


@pytest.fixture
def timeouts(pytester: pytest.Pytester) -> dict[str, float | None]:
    return _timeouts(pytester)


def test_the_constant_is_the_documented_600_seconds() -> None:
    spec = importlib.util.spec_from_file_location("spark_tests_conftest_const", _CONFTEST)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.POSTGRES_TEST_TIMEOUT_S == 600


def test_a_postgres_marked_test_gets_600_seconds(timeouts: dict[str, float | None]) -> None:
    assert timeouts["test_marked"] == 600
    assert timeouts["test_inside_a_marked_class"] == 600


def test_a_postgresql_parameter_gets_600_seconds(timeouts: dict[str, float | None]) -> None:
    assert timeouts["test_parametrised[postgresql]"] == 600
    assert timeouts["test_a_parameter_named_postgresql_without_the_mark[postgresql]"] == 600


def test_a_sqlite_test_keeps_the_default(timeouts: dict[str, float | None]) -> None:
    assert timeouts["test_parametrised[sqlite]"] is None


def test_an_unmarked_test_keeps_the_default(timeouts: dict[str, float | None]) -> None:
    assert timeouts["test_plain"] is None
    assert timeouts["test_a_parameter_named_postgresql_without_the_mark[a]"] is None


def test_a_longer_explicit_timeout_is_kept(timeouts: dict[str, float | None]) -> None:
    assert timeouts["test_marked_with_a_longer_timeout"] == 900
    assert timeouts["test_marked_with_a_longer_keyword_timeout"] == 1200


def test_a_shorter_explicit_timeout_on_a_postgres_test_is_raised(
    timeouts: dict[str, float | None],
) -> None:
    assert timeouts["test_marked_with_a_shorter_timeout"] == 600


def test_a_non_postgres_test_keeps_its_own_timeout(timeouts: dict[str, float | None]) -> None:
    assert timeouts["test_not_postgres_with_its_own_timeout"] == 300
