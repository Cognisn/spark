"""A local AWS stub for the managed plans live suite (test only, standard library only).

The managed SPARK instance in the live stack (``compose.plans.yaml``) sets
``AWS_ENDPOINT_URL`` to this server, so SPARK's own boto3 clients, unchanged, reach
it instead of AWS. It answers, on plain http, just enough of five services for
botocore to parse:

- Secrets Manager ``GetSecretValue`` (JSON protocol): the synthetic rate and client
  documents, by full ARN, each write a new version id;
- Amazon Bedrock ``ListFoundationModels`` and ``ListInferenceProfiles`` (the control
  plane conduit discovers through): two synthetic models in ``ap-southeast-2`` and an
  ``au.`` profile of each over ``ap-southeast-2`` and ``ap-southeast-4``;
- Bedrock runtime ``Converse``, ``ConverseStream`` (an ``application/vnd.amazon.eventstream``
  body) and ``InvokeModel`` (SPARK's suspension probe): while the account is
  suspended every call is refused with ``AccessDeniedException``; otherwise the probe's
  empty body is a ``ValidationException``;
- STS ``AssumeRole`` (query protocol) with synthetic temporary credentials;
- SES v2 ``SendEmail``: each message is recorded, never sent.

A reply's usage is scripted by directives in the newest user message:

- ``[[usage IN OUT]]`` or ``[[usage IN OUT CACHE_READ CACHE_WRITE]]`` reports those
  token counts (default :data:`DEFAULT_USAGE`), so a call's plan cost is known;
- ``[[sleep S]]`` waits S seconds before replying (a turn kept in flight).

Control routes for the suite, never part of any AWS API:

- ``PUT /_aws/secrets`` ``{"arn", "text"}`` stores a secret's next version;
- ``POST /_aws/suspend`` ``{"suspended": bool}`` turns the account's refusal on or off;
- ``GET /_aws/emails`` and ``GET /_aws/calls`` list what was received (never a key or
  a secret's value); ``GET /_aws/state``; ``POST /_aws/reset`` clears calls, mail and
  the suspension, keeping the secrets (``?all=1`` clears them too).

Every value it holds is synthetic: documentation account ids, made-up ARNs and model
ids, ``example.com`` addresses.
"""

from __future__ import annotations

import binascii
import json
import os
import re
import struct
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

REGION = "ap-southeast-2"
OTHER_REGION = "ap-southeast-4"
#: The synthetic base models; each has an ``au.`` geographic profile.
BASE_MODELS = ("example.model-a-v1:0", "example.model-b-v1:0")
REPLY = "Managed reply from the AWS stub."
#: Input, output, cache read and cache write tokens when no directive says otherwise.
DEFAULT_USAGE = (10, 5, 0, 0)
PORT = int(os.environ.get("AWS_STUB_PORT", "4566"))

_USAGE = re.compile(r"\[\[usage\s+(\d+)\s+(\d+)(?:\s+(\d+)\s+(\d+))?\s*\]\]")
_SLEEP = re.compile(r"\[\[sleep\s+(\d+(?:\.\d+)?)\s*\]\]")
_MODEL_PATH = re.compile(r"^/model/(?P<model>[^/]+)/(?P<op>converse-stream|converse|invoke)$")


class State:
    """What the stub holds; one per process."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.secrets: dict[str, tuple[str, str]] = {}
        self.suspended = False
        self.calls: list[dict[str, Any]] = []
        self.emails: list[dict[str, Any]] = []

    def reset(self, *, everything: bool = False) -> None:
        with self.lock:
            self.calls.clear()
            self.emails.clear()
            self.suspended = False
            if everything:
                self.secrets.clear()

    def record(self, entry: dict[str, Any], peer: str | None = None) -> None:
        with self.lock:
            self.calls.append({"at": time.time(), "peer": peer, **entry})


STATE = State()


def _text_of(content: Any) -> str:
    if not isinstance(content, list):
        return ""
    return " ".join(str(b.get("text", "")) for b in content if isinstance(b, dict))


def newest_user_text(messages: Any) -> str:
    """The text of the newest user message that carries text (a tool result has none)."""
    for message in reversed(messages if isinstance(messages, list) else []):
        if isinstance(message, dict) and message.get("role") == "user":
            text = _text_of(message.get("content"))
            if text.strip():
                return text
    return ""


def usage_for(text: str) -> dict[str, int]:
    found = _USAGE.search(text)
    counts = list(DEFAULT_USAGE)
    if found:
        counts = [int(found.group(i)) if found.group(i) else 0 for i in range(1, 5)]
    usage = {"inputTokens": counts[0], "outputTokens": counts[1]}
    if counts[2]:
        usage["cacheReadInputTokens"] = counts[2]
    if counts[3]:
        usage["cacheWriteInputTokens"] = counts[3]
    usage["totalTokens"] = sum(counts)
    return usage


def sleep_for(text: str) -> float:
    found = _SLEEP.search(text)
    return float(found.group(1)) if found else 0.0


# -- The event stream encoding (application/vnd.amazon.eventstream) -------------------------


def _header(name: str, value: str) -> bytes:
    raw_name, raw_value = name.encode(), value.encode()
    return (
        struct.pack("!B", len(raw_name))
        + raw_name
        + struct.pack("!BH", 7, len(raw_value))
        + raw_value
    )


def event_message(event_type: str, payload: dict[str, Any]) -> bytes:
    """One event-stream message: prelude, its CRC, headers, payload, message CRC."""
    headers = (
        _header(":event-type", event_type)
        + _header(":content-type", "application/json")
        + _header(":message-type", "event")
    )
    body = json.dumps(payload).encode()
    total = 12 + len(headers) + len(body) + 4
    prelude = struct.pack("!II", total, len(headers))
    prelude += struct.pack("!I", binascii.crc32(prelude) & 0xFFFFFFFF)
    message = prelude + headers + body
    return message + struct.pack("!I", binascii.crc32(message) & 0xFFFFFFFF)


def stream_events(usage: dict[str, int]) -> bytes:
    return b"".join(
        [
            event_message("messageStart", {"role": "assistant"}),
            event_message("contentBlockDelta", {"contentBlockIndex": 0, "delta": {"text": REPLY}}),
            event_message("contentBlockStop", {"contentBlockIndex": 0}),
            event_message("messageStop", {"stopReason": "end_turn"}),
            event_message("metadata", {"usage": usage, "metrics": {"latencyMs": 1}}),
        ]
    )


# -- Answers -----------------------------------------------------------------------------------


def _model_arn(model: str, region: str = REGION) -> str:
    return f"arn:aws:bedrock:{region}::foundation-model/{model}"


def foundation_models() -> dict[str, Any]:
    return {
        "modelSummaries": [
            {
                "modelArn": _model_arn(m),
                "modelId": m,
                "modelName": m,
                "providerName": "Example",
                "inputModalities": ["TEXT"],
                "outputModalities": ["TEXT"],
                "responseStreamingSupported": True,
                "inferenceTypesSupported": ["ON_DEMAND", "INFERENCE_PROFILE"],
                "modelLifecycle": {"status": "ACTIVE"},
            }
            for m in BASE_MODELS
        ]
    }


def inference_profiles() -> dict[str, Any]:
    stamp = "2026-01-01T00:00:00Z"
    return {
        "inferenceProfileSummaries": [
            {
                "inferenceProfileName": f"AU {m}",
                "inferenceProfileId": f"au.{m}",
                "inferenceProfileArn": (
                    f"arn:aws:bedrock:{REGION}:111122223333:inference-profile/au.{m}"
                ),
                "createdAt": stamp,
                "updatedAt": stamp,
                "status": "ACTIVE",
                "type": "SYSTEM_DEFINED",
                "models": [{"modelArn": _model_arn(m, r)} for r in (REGION, OTHER_REGION)],
            }
            for m in BASE_MODELS
        ]
    }


def _assume_role_xml(session: str) -> str:
    expires = (datetime.now(UTC) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    token = uuid.uuid4().hex
    return (
        '<AssumeRoleResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/">'
        "<AssumeRoleResult><Credentials>"
        f"<AccessKeyId>ASIAEXAMPLE{token[:9].upper()}</AccessKeyId>"
        f"<SecretAccessKey>stub-{token}-dev-only</SecretAccessKey>"
        f"<SessionToken>stub-session-{token}</SessionToken>"
        f"<Expiration>{expires}</Expiration>"
        "</Credentials><AssumedRoleUser>"
        f"<AssumedRoleId>AROAEXAMPLESTUB:{session}</AssumedRoleId>"
        f"<Arn>arn:aws:sts::111122223333:assumed-role/example-spark-mail/{session}</Arn>"
        "</AssumedRoleUser></AssumeRoleResult>"
        f"<ResponseMetadata><RequestId>{uuid.uuid4()}</RequestId></ResponseMetadata>"
        "</AssumeRoleResponse>"
    )


def _mail_record(body: dict[str, Any]) -> dict[str, Any]:
    simple = (body.get("Content") or {}).get("Simple") or {}
    text = ((simple.get("Body") or {}).get("Text") or {}).get("Data", "")
    html = ((simple.get("Body") or {}).get("Html") or {}).get("Data", "")
    return {
        "at": time.time(),
        "from": body.get("FromEmailAddress"),
        "to": list((body.get("Destination") or {}).get("ToAddresses") or []),
        "reply_to": list(body.get("ReplyToAddresses") or []),
        "subject": (simple.get("Subject") or {}).get("Data", ""),
        "text": text,
        "html": html,
        "tags": {t["Name"]: t["Value"] for t in body.get("EmailTags") or []},
        "configuration_set": body.get("ConfigurationSetName"),
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "spark-live-aws-stub"
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        return

    # -- plumbing --------------------------------------------------------------------------

    def _record(self, entry: dict[str, Any]) -> None:
        STATE.record(entry, peer=str(self.client_address[0]))

    def _body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def _send(self, status: int, body: bytes, content_type: str, **headers: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("x-amzn-RequestId", str(uuid.uuid4()))
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, payload: Any, content_type: str = "application/json") -> None:
        self._send(status, json.dumps(payload).encode(), content_type)

    def _error(self, status: int, code: str, message: str, *, json_protocol: bool = False) -> None:
        if json_protocol:
            payload = {"__type": code, "message": message}
            self._send(status, json.dumps(payload).encode(), "application/x-amz-json-1.1")
            return
        self._send(
            status,
            json.dumps({"message": message}).encode(),
            "application/json",
            x_amzn_ErrorType=f"{code}:http://internal.amazon.com/coral/com.amazon.stub/",
        )

    # -- routes ----------------------------------------------------------------------------

    def do_GET(self) -> None:
        url = urlparse(self.path)
        if url.path == "/foundation-models":
            self._record({"service": "bedrock", "action": "ListFoundationModels"})
            self._json(200, foundation_models())
        elif url.path == "/inference-profiles":
            self._record({"service": "bedrock", "action": "ListInferenceProfiles"})
            self._json(200, inference_profiles())
        elif url.path == "/_aws/emails":
            with STATE.lock:
                self._json(200, list(STATE.emails))
        elif url.path == "/_aws/calls":
            with STATE.lock:
                self._json(200, list(STATE.calls))
        elif url.path == "/_aws/state":
            with STATE.lock:
                versions = {arn: v for arn, (_, v) in STATE.secrets.items()}
                self._json(200, {"suspended": STATE.suspended, "secrets": versions})
        else:
            self._error(404, "UnknownOperationException", "not served by the stub")

    def do_PUT(self) -> None:
        if urlparse(self.path).path != "/_aws/secrets":
            self._error(404, "UnknownOperationException", "not served by the stub")
            return
        body = json.loads(self._body() or b"{}")
        version = str(uuid.uuid4())
        with STATE.lock:
            STATE.secrets[str(body["arn"])] = (str(body["text"]), version)
        self._json(200, {"version_id": version})

    def do_POST(self) -> None:
        url = urlparse(self.path)
        raw = self._body()
        if url.path == "/_aws/suspend":
            with STATE.lock:
                STATE.suspended = bool(json.loads(raw or b"{}").get("suspended"))
            self._json(200, {"suspended": STATE.suspended})
        elif url.path == "/_aws/reset":
            STATE.reset(everything=parse_qs(url.query).get("all") == ["1"])
            self._json(200, {"reset": True})
        elif url.path == "/v2/email/outbound-emails":
            self._send_email(json.loads(raw or b"{}"))
        elif (match := _MODEL_PATH.match(url.path)) is not None:
            self._runtime(unquote(match["model"]), match["op"], raw)
        elif self.headers.get("X-Amz-Target", "").startswith("secretsmanager."):
            self._secrets(self.headers["X-Amz-Target"], json.loads(raw or b"{}"))
        elif url.path == "/" and b"Action=AssumeRole" in raw:
            self._assume_role(parse_qs(raw.decode()))
        else:
            self._error(404, "UnknownOperationException", "not served by the stub")

    # -- services ------------------------------------------------------------------------

    def _secrets(self, target: str, body: dict[str, Any]) -> None:
        action = target.split(".", 1)[1]
        arn = str(body.get("SecretId", ""))
        self._record({"service": "secretsmanager", "action": action, "secret_id": arn})
        if action != "GetSecretValue":
            self._error(400, "InvalidRequestException", "not served", json_protocol=True)
            return
        with STATE.lock:
            found = STATE.secrets.get(arn)
        if found is None:
            self._error(
                400,
                "ResourceNotFoundException",
                "Secrets Manager can't find the specified secret.",
                json_protocol=True,
            )
            return
        text, version = found
        self._json(
            200,
            {
                "ARN": arn,
                "Name": arn.rsplit(":", 1)[-1],
                "VersionId": version,
                "SecretString": text,
                "VersionStages": ["AWSCURRENT"],
                "CreatedDate": time.time(),
            },
            "application/x-amz-json-1.1",
        )

    def _runtime(self, model: str, op: str, raw: bytes) -> None:
        action = {"converse": "Converse", "converse-stream": "ConverseStream"}.get(
            op, "InvokeModel"
        )
        with STATE.lock:
            suspended = STATE.suspended
        if action == "InvokeModel":
            self._record({"service": "bedrock-runtime", "action": action, "model_id": model})
            if suspended:
                self._error(403, "AccessDeniedException", "explicit deny in a policy (stub)")
            else:
                self._error(400, "ValidationException", "Malformed input request (stub)")
            return
        body = json.loads(raw or b"{}")
        text = newest_user_text(body.get("messages"))
        usage = usage_for(text)
        self._record(
            {
                "service": "bedrock-runtime",
                "action": action,
                "model_id": model,
                "usage": usage,
                "user": text[-2000:],
                "refused": suspended,
            }
        )
        if suspended:
            self._error(403, "AccessDeniedException", "explicit deny in a policy (stub)")
            return
        pause = sleep_for(text)
        if pause:
            time.sleep(pause)
        if action == "ConverseStream":
            self._send(200, stream_events(usage), "application/vnd.amazon.eventstream")
            return
        self._json(
            200,
            {
                "output": {"message": {"role": "assistant", "content": [{"text": REPLY}]}},
                "stopReason": "end_turn",
                "usage": usage,
                "metrics": {"latencyMs": 1},
            },
        )

    def _assume_role(self, form: dict[str, list[str]]) -> None:
        session = (form.get("RoleSessionName") or [""])[0]
        self._record(
            {
                "service": "sts",
                "action": "AssumeRole",
                "role_arn": (form.get("RoleArn") or [""])[0],
                "role_session_name": session,
                "external_id_sent": bool(form.get("ExternalId")),
            }
        )
        self._send(200, _assume_role_xml(session).encode(), "text/xml")

    def _send_email(self, body: dict[str, Any]) -> None:
        record = _mail_record(body)
        with STATE.lock:
            STATE.emails.append(record)
        self._record({"service": "sesv2", "action": "SendEmail", "kind": record["tags"]})
        self._json(200, {"MessageId": f"stub-{uuid.uuid4().hex}"})


def make_server(host: str = "0.0.0.0", port: int = PORT) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server


if __name__ == "__main__":
    make_server().serve_forever()
