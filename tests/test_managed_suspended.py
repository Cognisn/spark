"""A managed connection suspended by its provider (MP15).

conduit reports every Bedrock refusal as a rejection. On the deployment's managed
connection only, the service asks Bedrock once more with an empty request: an
``AccessDeniedException`` means the provider has suspended the role, and the caller
sees :class:`ProviderSuspended` with its own message; a validation error means an
ordinary refusal, which stands. The answer is kept for five minutes. A suspension is
reported to the plan meter (read the plan soon, audit) at most once every five
minutes. Every AWS call is stubbed (botocore's Stubber); nothing reaches AWS.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from typing import Any

import boto3
import pytest
from botocore.stub import Stubber
from conduit import ProviderError, ProviderFailure

from spark.connections import service as service_module
from spark.connections.service import ModelCallFailed, ProviderSuspended
from spark.usage import plan as meter
from tests.model_helpers import stub_connection, stub_runtime

MODEL = "stub-echo"
REGION = "ap-southeast-2"


def _refuse(request: Any, index: int) -> Any:
    raise ProviderError(ProviderFailure.REJECTED)


class Probe:
    """Bedrock runtime clients whose invoke_model answers with the queued error codes."""

    def __init__(self) -> None:
        self.codes: list[str] = []
        self.regions: list[str] = []
        self.calls = 0

    def __call__(self, region: str) -> Any:
        self.regions.append(region)
        client = boto3.client(
            "bedrock-runtime",
            region_name=region,
            aws_access_key_id="AKIAEXAMPLE",
            aws_secret_access_key="example-dev-only",
        )
        stubber = Stubber(client)
        code = self.codes.pop(0)
        stubber.add_client_error(
            "invoke_model",
            service_error_code=code,
            http_status_code=403 if code == "AccessDeniedException" else 400,
        )
        stubber.activate()
        self.calls += 1
        return client


@pytest.fixture()
def probe(monkeypatch: pytest.MonkeyPatch) -> Iterator[Probe]:
    found = Probe()
    monkeypatch.setattr(service_module, "probe_client", found)
    monkeypatch.setattr(service_module, "_RETRY_DELAY_S", 0.0)
    service_module.forget_probes()
    yield found
    service_module.forget_probes()


@pytest.fixture()
def reported(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    seen: list[tuple[str, str]] = []

    def suspended(connection_id: str, model_id: str, **kwargs: Any) -> bool:
        seen.append((connection_id, model_id))
        return True

    monkeypatch.setattr(meter, "suspended", suspended)
    return seen


def _runtime(*, managed: bool) -> Any:
    connection = dataclasses.replace(
        stub_connection("aws-bedrock", script="refuse"),
        name="Bedrock",
        settings={
            "kind": "stub",
            "not_for_production": True,
            "script": "refuse",
            "region": REGION,
        },
        managed=managed,
    )
    return stub_runtime(connections=[connection], scripts={"refuse": _refuse})


def _invoke(runtime: Any) -> None:
    runtime.service(f"aws-bedrock/{MODEL}").invoke_model([{"role": "user", "content": "hi"}])


class TestManaged:
    def test_access_denied_means_suspended(self, probe: Probe, reported: list[Any]) -> None:
        probe.codes = ["AccessDeniedException"]
        runtime = _runtime(managed=True)
        try:
            with pytest.raises(ProviderSuspended) as refused:
                _invoke(runtime)
        finally:
            runtime.close()
        assert isinstance(refused.value, ModelCallFailed)
        assert str(refused.value) == (
            "Bedrock has been suspended by your provider. "
            "Ask your administrator to contact your provider."
        )
        assert probe.regions == [REGION]
        assert reported == [("aws-bedrock", MODEL)]

    def test_a_validation_error_is_an_ordinary_refusal(
        self, probe: Probe, reported: list[Any]
    ) -> None:
        probe.codes = ["ValidationException"]
        runtime = _runtime(managed=True)
        try:
            with pytest.raises(ModelCallFailed) as refused:
                _invoke(runtime)
        finally:
            runtime.close()
        assert not isinstance(refused.value, ProviderSuspended)
        assert probe.calls == 1
        assert reported == []

    def test_the_answer_is_kept_for_five_minutes(
        self, probe: Probe, reported: list[Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = [1000.0]
        monkeypatch.setattr(service_module.time, "monotonic", lambda: clock[0])
        probe.codes = ["AccessDeniedException", "ValidationException"]
        runtime = _runtime(managed=True)
        try:
            for _ in range(2):
                with pytest.raises(ProviderSuspended):
                    _invoke(runtime)
            assert probe.calls == 1
            clock[0] += service_module.PROBE_SECONDS + 1
            with pytest.raises(ModelCallFailed) as refused:
                _invoke(runtime)
            assert not isinstance(refused.value, ProviderSuspended)
            assert probe.calls == 2
        finally:
            runtime.close()


class TestUnmanaged:
    def test_an_unmanaged_connection_is_never_probed(
        self, probe: Probe, reported: list[Any]
    ) -> None:
        probe.codes = ["AccessDeniedException"]
        runtime = _runtime(managed=False)
        try:
            with pytest.raises(ModelCallFailed) as refused:
                _invoke(runtime)
        finally:
            runtime.close()
        assert not isinstance(refused.value, ProviderSuspended)
        assert probe.calls == 0
        assert reported == []


class TestReporting:
    """:func:`spark.usage.plan.suspended`: refresh soon and audit, once per five minutes."""

    class Bridge:
        def __init__(self) -> None:
            self.calls: list[tuple[Any, ...]] = []

        def call(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
            self.calls.append((fn, *args))
            return None

    def test_reported_once_every_five_minutes(self) -> None:
        bridge = self.Bridge()
        meter.install(bridge)
        clock = [0.0]
        try:
            assert meter.suspended("aws-bedrock", MODEL, monotonic=lambda: clock[0])
            clock[0] = meter.SUSPENDED_EVERY - 1
            assert not meter.suspended("aws-bedrock", MODEL, monotonic=lambda: clock[0])
            clock[0] = meter.SUSPENDED_EVERY + 1
            assert meter.suspended("aws-bedrock", MODEL, monotonic=lambda: clock[0])
        finally:
            meter.install(None)
        assert len(bridge.calls) == 2

    def test_nothing_reported_without_a_database(self) -> None:
        meter.install(None)
        assert not meter.suspended("aws-bedrock", MODEL, monotonic=lambda: 0.0)


@pytest.mark.usefixtures("server_mode")
class TestRecorded:
    async def test_the_suspension_is_audited_and_the_plan_read_soon(
        self, spark_db: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from spark.database import plans as plans_repo
        from spark.identity import audit
        from spark.plans.service import REFRESH_SOON_REASON

        events: list[tuple[Any, ...]] = []

        async def emit(action: str, outcome: str = "success", **fields: Any) -> None:
            events.append((action, outcome, fields))

        monkeypatch.setattr(audit, "emit", emit)
        await meter._record_suspension(spark_db, "aws-bedrock", MODEL)
        assert await plans_repo.get_state(spark_db, REFRESH_SOON_REASON) == "suspended by provider"
        [(action, outcome, fields)] = events
        assert (action, outcome) == (audit.PLANS_SUSPENDED, "failure")
        assert fields["resource_id"] == "aws-bedrock"


@pytest.fixture()
def server_mode() -> Iterator[None]:
    from spark import mode
    from spark.mode import DatabaseSettings, Dialect, Mode, RuntimeSettings

    mode.configure(RuntimeSettings(Mode.SERVER, DatabaseSettings(Dialect.POSTGRESQL, url="x")))
    try:
        yield
    finally:
        mode.reset()
