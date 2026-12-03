"""The AWS stub of the managed plans live suite, checked without a stack (the default suite runs it).

The live managed plans suite (``test_managed_plans_live.py``) points SPARK's own boto3
clients at :mod:`tests.live.aws_stub` through ``AWS_ENDPOINT_URL``. These checks run
real botocore clients against the stub in process, so a stub that answers outside the
shape botocore parses fails here, not in the stack. Nothing here reaches AWS: every
client is given the stub's local address and synthetic credentials.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from typing import Any

import boto3
import httpx
import pytest
from botocore.config import Config
from botocore.exceptions import ClientError

from tests.live import aws_stub
from tests.plans_helpers import CLIENT_ARN, RATES_ARN, client_doc, rates_doc

REGION = "ap-southeast-2"


@pytest.fixture()
def stub() -> Iterator[str]:
    server = aws_stub.make_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield url
    finally:
        server.shutdown()
        server.server_close()
        aws_stub.STATE.reset(everything=True)


@pytest.fixture(autouse=True)
def _synthetic_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAEXAMPLESTUBONLY")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "stub-secret-dev-only")
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    for name in ("AWS_PROFILE", "AWS_SESSION_TOKEN", "AWS_ENDPOINT_URL"):
        monkeypatch.delenv(name, raising=False)


def _client(service: str, url: str) -> Any:
    config = Config(retries={"total_max_attempts": 1, "mode": "standard"})
    return boto3.client(service, region_name=REGION, endpoint_url=url, config=config)


def _put(url: str, arn: str, text: str) -> str:
    resp = httpx.put(f"{url}/_aws/secrets", json={"arn": arn, "text": text})
    assert resp.status_code == 200, resp.text
    version: str = resp.json()["version_id"]
    return version


def test_a_secret_is_read_by_its_full_arn_with_its_version(stub: str) -> None:
    version = _put(stub, RATES_ARN, json.dumps(rates_doc()))
    answer = _client("secretsmanager", stub).get_secret_value(SecretId=RATES_ARN)
    assert json.loads(answer["SecretString"]) == rates_doc()
    assert answer["VersionId"] == version
    second = _put(stub, RATES_ARN, json.dumps(rates_doc(margin="0.25")))
    assert second != version
    answer = _client("secretsmanager", stub).get_secret_value(SecretId=RATES_ARN)
    assert answer["VersionId"] == second


def test_an_unknown_secret_is_refused_as_aws_refuses_it(stub: str) -> None:
    with pytest.raises(ClientError) as raised:
        _client("secretsmanager", stub).get_secret_value(SecretId=CLIENT_ARN)
    assert raised.value.response["Error"]["Code"] == "ResourceNotFoundException"


def test_the_endpoint_comes_from_the_environment_as_in_the_stack(
    stub: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SPARK sets no endpoint: the stack's AWS_ENDPOINT_URL reaches every boto3 client."""
    _put(stub, CLIENT_ARN, json.dumps(client_doc()))
    monkeypatch.setenv("AWS_ENDPOINT_URL", stub)
    answer = boto3.client("secretsmanager", region_name=REGION).get_secret_value(
        SecretId=CLIENT_ARN
    )
    assert json.loads(answer["SecretString"])["client_id"] == "c01"


def test_the_control_plane_lists_the_synthetic_models_and_profiles(stub: str) -> None:
    control = _client("bedrock", stub)
    models = control.list_foundation_models(byInferenceType="ON_DEMAND")["modelSummaries"]
    assert {m["modelId"] for m in models} == set(aws_stub.BASE_MODELS)
    assert all(m["modelArn"].startswith(f"arn:aws:bedrock:{REGION}::") for m in models)
    profiles = control.list_inference_profiles(maxResults=1000)["inferenceProfileSummaries"]
    ids = {p["inferenceProfileId"] for p in profiles}
    assert ids == {f"au.{m}" for m in aws_stub.BASE_MODELS}
    regions = {a["modelArn"].split(":")[3] for p in profiles for a in p["models"]}
    assert regions == {"ap-southeast-2", "ap-southeast-4"}


def _usage_of(stream: Any) -> tuple[str, dict[str, int], str]:
    text, usage, stop = "", {}, ""
    for event in stream:
        if "contentBlockDelta" in event:
            text += event["contentBlockDelta"]["delta"]["text"]
        elif "messageStop" in event:
            stop = event["messageStop"]["stopReason"]
        elif "metadata" in event:
            usage = event["metadata"]["usage"]
    return text, usage, stop


def _message(text: str) -> list[dict[str, Any]]:
    return [{"role": "user", "content": [{"text": text}]}]


def test_converse_stream_reports_the_usage_the_directive_asks_for(stub: str) -> None:
    runtime = _client("bedrock-runtime", stub)
    answer = runtime.converse_stream(
        modelId="au.example.model-a-v1:0",
        messages=_message("hello [[usage 1000 500 2000 400]]"),
    )
    text, usage, stop = _usage_of(answer["stream"])
    assert text == aws_stub.REPLY
    assert stop == "end_turn"
    assert usage == {
        "inputTokens": 1000,
        "outputTokens": 500,
        "cacheReadInputTokens": 2000,
        "cacheWriteInputTokens": 400,
        "totalTokens": 3900,
    }
    calls = httpx.get(f"{stub}/_aws/calls").json()
    assert [c["action"] for c in calls] == ["ConverseStream"]
    assert calls[0]["model_id"] == "au.example.model-a-v1:0"
    assert calls[0]["usage"]["inputTokens"] == 1000


def test_converse_without_a_directive_reports_the_default_usage(stub: str) -> None:
    answer = _client("bedrock-runtime", stub).converse(
        modelId="example.model-b-v1:0", messages=_message("hello")
    )
    assert answer["output"]["message"]["content"][0]["text"] == aws_stub.REPLY
    assert answer["usage"]["inputTokens"] == aws_stub.DEFAULT_USAGE[0]
    assert answer["usage"]["outputTokens"] == aws_stub.DEFAULT_USAGE[1]


def test_a_sleep_directive_holds_the_reply(stub: str) -> None:
    started = time.monotonic()
    answer = _client("bedrock-runtime", stub).converse_stream(
        modelId="au.example.model-a-v1:0", messages=_message("slow [[sleep 1]]")
    )
    _usage_of(answer["stream"])
    assert time.monotonic() - started >= 1


def test_only_the_newest_user_message_is_read_for_directives(stub: str) -> None:
    messages = [
        *_message("first [[usage 9 9 9 9]]"),
        {"role": "assistant", "content": [{"text": "ok"}]},
        *_message("second [[usage 7 3]]"),
    ]
    answer = _client("bedrock-runtime", stub).converse(
        modelId="au.example.model-a-v1:0", messages=messages
    )
    assert answer["usage"]["inputTokens"] == 7 and answer["usage"]["outputTokens"] == 3
    assert answer["usage"].get("cacheReadInputTokens", 0) == 0


def test_a_suspended_account_is_refused_with_access_denied(stub: str) -> None:
    httpx.post(f"{stub}/_aws/suspend", json={"suspended": True}).raise_for_status()
    runtime = _client("bedrock-runtime", stub)
    with pytest.raises(ClientError) as raised:
        runtime.converse_stream(modelId="au.example.model-a-v1:0", messages=_message("hi"))
    assert raised.value.response["Error"]["Code"] == "AccessDeniedException"
    with pytest.raises(ClientError) as probed:
        runtime.invoke_model(modelId="au.example.model-a-v1:0", body=b"{}")
    assert probed.value.response["Error"]["Code"] == "AccessDeniedException"


def test_the_probe_of_an_account_in_good_standing_is_a_validation_error(
    stub: str,
) -> None:
    """SPARK's suspension probe sends an empty body: only AccessDeniedException means
    suspended, so a healthy account must answer something else."""
    with pytest.raises(ClientError) as probed:
        _client("bedrock-runtime", stub).invoke_model(modelId="au.example.model-a-v1:0", body=b"{}")
    assert probed.value.response["Error"]["Code"] == "ValidationException"


def test_the_sending_role_is_assumed_and_mail_is_recorded(stub: str) -> None:
    sts = _client("sts", stub)
    answer = sts.assume_role(
        RoleArn="arn:aws:iam::111122223333:role/example-spark-mail",
        RoleSessionName="spark-live-managed",
        ExternalId="example-external-id",
        DurationSeconds=3600,
    )
    creds = answer["Credentials"]
    assert creds["AccessKeyId"].startswith("ASIA")
    ses = boto3.client(
        "sesv2",
        region_name=REGION,
        endpoint_url=stub,
        aws_access_key_id=creds["AccessKeyId"],
        aws_secret_access_key=creds["SecretAccessKey"],
        aws_session_token=creds["SessionToken"],
    )
    sent = ses.send_email(
        FromEmailAddress="SPARK <noreply@example.com>",
        Destination={"ToAddresses": ["admin@example.com"]},
        ReplyToAddresses=["reply@example.com"],
        Content={
            "Simple": {
                "Subject": {"Data": "A subject"},
                "Body": {"Text": {"Data": "Open http://127.0.0.1:1/x?token=abc"}},
            }
        },
        EmailTags=[{"Name": "kind", "Value": "invitation"}],
        ConfigurationSetName="spark-live",
    )
    assert sent["MessageId"]
    mail = httpx.get(f"{stub}/_aws/emails").json()
    assert len(mail) == 1
    assert mail[0]["to"] == ["admin@example.com"]
    assert mail[0]["reply_to"] == ["reply@example.com"]
    assert mail[0]["subject"] == "A subject"
    assert "token=abc" in mail[0]["text"]
    assert mail[0]["tags"] == {"kind": "invitation"}
    assert mail[0]["configuration_set"] == "spark-live"
    calls = {c["action"]: c for c in httpx.get(f"{stub}/_aws/calls").json()}
    assert calls["AssumeRole"]["role_session_name"] == "spark-live-managed"
    assert calls["AssumeRole"]["external_id_sent"] is True


def test_reset_clears_calls_and_mail_but_keeps_the_secrets(stub: str) -> None:
    _put(stub, RATES_ARN, json.dumps(rates_doc()))
    _client("bedrock-runtime", stub).converse(
        modelId="au.example.model-a-v1:0", messages=_message("x")
    )
    httpx.post(f"{stub}/_aws/suspend", json={"suspended": True}).raise_for_status()
    httpx.post(f"{stub}/_aws/reset").raise_for_status()
    assert httpx.get(f"{stub}/_aws/calls").json() == []
    assert httpx.get(f"{stub}/_aws/state").json()["suspended"] is False
    answer = _client("secretsmanager", stub).get_secret_value(SecretId=RATES_ARN)
    assert json.loads(answer["SecretString"]) == rates_doc()
