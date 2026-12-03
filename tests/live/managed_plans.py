"""The managed instance and the AWS stub for the live managed plans suite.

``compose.plans.yaml`` beside this file adds to the live stack a second SPARK instance,
managed as a provider would host it (``bootstrap.bedrock.managed``, the three
``plans.*`` settings, mail through the SES sending role, the mail settings locked by
the deployment), and a local AWS stub (:mod:`tests.live.aws_stub`) that every boto3
client of that instance reaches through ``AWS_ENDPOINT_URL``. The stack's own web,
web2 and workers stay as they are: the unmanaged instance the suite compares with.

:func:`start` builds the managed instance from nothing on each run: its database is
dropped and created again, its konfig store and files volumes removed, the synthetic
plan documents written to the stub, and ``spark migrate && spark bootstrap`` run, so
the plan month starts empty and the run's arithmetic holds. :func:`stop` removes the
managed services and the stub; the stack itself is left running.

Every value is synthetic: the account ids are AWS's documentation examples, the ARNs,
role and model ids are made up, the prices are no provider's price list, and every
address is at ``example.com``.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import httpx

from tests.live.client import Browser
from tests.live.conftest import Person, Stack, new_password, wait_for
from tests.plans_helpers import CLIENT_ARN, CLIENT_ID, RATES_ARN, client_doc, rates_doc

HERE = Path(__file__).resolve().parent
COMPOSE_FILE = HERE / "compose.plans.yaml"
SERVICES = (
    "aws-stub",
    "managed-db",
    "managed-migrate",
    "managed-web",
    "managed-worker",
)
DATABASE = "spark_managed"

#: Offsets in the slot's port block beside the stack's own (stack.py's OFFSETS).
WEB_OFFSET = 3
AWS_OFFSET = 12

CONNECTION = "aws-bedrock"
CONNECTION_NAME = "Bedrock"
#: The managed connection's models: one through the Australian geographic profile and
#: one in-Region, both priced by the synthetic rate document.
MODEL_AU = "au.example.model-a-v1:0"
MODEL_B = "example.model-b-v1:0"
ADMIN_EMAIL = "plans-admin@example.com"
REQUESTS_TO = "plans-requests@example.com"
SENDING_ROLE = "arn:aws:iam::111122223333:role/example-spark-mail"
SENDER = "noreply@example.com"
INSTANCE_ID = "live-managed"
#: The deployment lock of a managed instance, as the operator guide recommends.
LOCKED_KEYS = "mail.transport,mail.ses.*"
EXTERNAL_ID = "example-external-id-dev-only"

#: The plan: one Australian dollar a month, so a few calls cross every threshold.
PLAN_AMOUNT = Decimal(1)
TOP_UP = "topup-100-aud"
TOP_UP_AMOUNT = Decimal(100)


def rates() -> dict[str, Any]:
    return rates_doc()


def client(**changes: Any) -> dict[str, Any]:
    return client_doc(plan={"currency": "AUD", "amount": str(PLAN_AMOUNT)}, **changes)


# -- The cost of a call, worked by hand ---------------------------------------------------------

#: The synthetic rate document's prices in USD per million tokens (input, output, cache
#: read, cache write), copied here by hand from tests/plans_helpers.rates_doc so this
#: arithmetic does not use SPARK's own pricing code.
PRICES = {
    MODEL_AU: (Decimal("2.75"), Decimal("13.75"), Decimal("0.25"), Decimal("3.125")),
    MODEL_B: (Decimal("0.8"), Decimal(4), Decimal("0.08"), Decimal(1)),
}
MARGIN, USD_AUD, BUFFER = Decimal("0.2"), Decimal("1.5"), Decimal("0.05")
MICRO = Decimal("0.000001")


def aud_cost(model: str, tokens: tuple[int, int, int, int]) -> Decimal:
    """docs/managed-plans-rates.md's formula for an AUD plan, rounded once, half up."""
    usd = sum(Decimal(n) * p for n, p in zip(tokens, PRICES[model], strict=True)) / Decimal(
        1_000_000
    )
    plan = usd * (1 + MARGIN) * USD_AUD * (1 + BUFFER)
    return plan.quantize(MICRO, rounding=ROUND_HALF_UP)


def output_tokens_for(model: str, target: Decimal) -> int:
    """Output tokens (with 10 input) whose cost lands just past ``target`` AUD."""
    _, out, _, _ = PRICES[model]
    per = out * (1 + MARGIN) * USD_AUD * (1 + BUFFER) / Decimal(1_000_000)
    return int(target / per) + 1


# -- The stack ----------------------------------------------------------------------------------


@dataclass
class Managed:
    """The managed instance: its URLs, its database and the stub's control routes."""

    stack: Stack
    base_url: str
    aws_url: str
    env: dict[str, str]

    # -- docker ----------------------------------------------------------------------------

    def compose(self, *args: str, check: bool = True, stdin: str | None = None) -> str:
        done = subprocess.run(
            [*self.stack.state["compose"], "-f", str(COMPOSE_FILE), *args],
            capture_output=True,
            text=True,
            check=False,
            input=stdin,
            env={**os.environ, **self.env},
        )
        if check and done.returncode != 0:
            raise AssertionError(f"docker compose {' '.join(args)}: {done.stderr}")
        return done.stdout + done.stderr

    # -- database (observation only) -------------------------------------------------------

    @property
    def database_url(self) -> str:
        url = str(self.stack.state["postgres_url"])
        return url.rsplit("/", 1)[0] + "/" + DATABASE

    def sql(self, query: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        import psycopg

        with psycopg.connect(self.database_url, autocommit=True) as conn:
            return list(conn.execute(query, params).fetchall())

    # -- the AWS stub ----------------------------------------------------------------------

    def put_secret(self, arn: str, text: str) -> str:
        resp = httpx.put(f"{self.aws_url}/_aws/secrets", json={"arn": arn, "text": text})
        assert resp.status_code == 200, resp.text
        return str(resp.json()["version_id"])

    def put_documents(self, rates_text: str | None = None, client_text: str | None = None) -> None:
        if rates_text is not None:
            self.put_secret(RATES_ARN, rates_text)
        if client_text is not None:
            self.put_secret(CLIENT_ARN, client_text)

    def suspend(self, suspended: bool) -> None:
        httpx.post(f"{self.aws_url}/_aws/suspend", json={"suspended": suspended}).raise_for_status()

    def emails(self, *, to: str | None = None, kind: str | None = None) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = httpx.get(f"{self.aws_url}/_aws/emails").json()
        return [
            m
            for m in found
            if (to is None or to in m["to"]) and (kind is None or m["tags"].get("kind") == kind)
        ]

    def calls(self, action: str | None = None, since: float = 0.0) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = httpx.get(f"{self.aws_url}/_aws/calls").json()
        return [c for c in found if (action is None or c["action"] == action) and c["at"] >= since]

    def secret_reads(self, since: float = 0.0) -> list[dict[str, Any]]:
        return self.calls("GetSecretValue", since)


def _ports(stack: Stack) -> tuple[int, int]:
    base = int(stack.state["ports"]["web"])
    return base + WEB_OFFSET, base + AWS_OFFSET


def _settings(stack: Stack, web_port: int) -> dict[str, str]:
    """The managed instance's settings: start-up configuration, as a deployment sets it."""
    spark_env = Path(stack.state["sandbox"]) / "live" / "spark.env"
    found = dict(
        line.split("=", 1)
        for line in spark_env.read_text("utf-8").splitlines()
        if "=" in line and not line.startswith("#")
    )
    user, password = found["POSTGRES_USER"], found["POSTGRES_PASSWORD"]
    from cryptography.fernet import Fernet

    return {
        # A konfig key of its own, new with each build of the instance (its store is too).
        "KONFIG_MASTER_KEY": Fernet.generate_key().decode(),
        "SPARK__DATABASE__URL": f"postgresql://{user}:{password}@postgres:5432/{DATABASE}",
        "SPARK__SERVER__PUBLIC_BASE_URL": f"http://127.0.0.1:{web_port}",
        "SPARK__WARDEN__SSO__ENABLED": "false",
        "SPARK__BOOTSTRAP__ADMIN__EMAIL": ADMIN_EMAIL,
        "SPARK__BOOTSTRAP__ADMIN__FIRST_NAME": "Plans",
        "SPARK__BOOTSTRAP__ADMIN__LAST_NAME": "Administrator",
        # The managed connection (MP14) and its plan (MP6).
        "SPARK__BOOTSTRAP__BEDROCK__MANAGED": "true",
        "SPARK__BOOTSTRAP__BEDROCK__NAME": CONNECTION_NAME,
        "SPARK__BOOTSTRAP__BEDROCK__REGION": "ap-southeast-2",
        "SPARK__BOOTSTRAP__BEDROCK__RESIDENCY_REGIONS": "ap-southeast-2,ap-southeast-4",
        "SPARK__BOOTSTRAP__BEDROCK__MODELS": f"{MODEL_AU},{MODEL_B}",
        "SPARK__PLANS__RATES_SECRET_ARN": RATES_ARN,
        "SPARK__PLANS__CLIENT_SECRET_ARN": CLIENT_ARN,
        "SPARK__PLANS__CLIENT_ID": CLIENT_ID,
        "SPARK__PLANS__REQUESTS__TO_ADDRESS": REQUESTS_TO,
        # System mail through the SES sending role (MP12), locked by the deployment (MP13).
        "SPARK__DEPLOYMENT__LOCKED_KEYS": LOCKED_KEYS,
        "SPARK__MAIL__TRANSPORT": "ses_role",
        "SPARK__MAIL__SES__ROLE_ARN": SENDING_ROLE,
        "SPARK__MAIL__SES__REGION": "ap-southeast-2",
        "SPARK__MAIL__SES__SENDER_ADDRESS": SENDER,
        "SPARK__MAIL__SES__SENDER_NAME": "SPARK managed",
        "SPARK__MAIL__SES__CONFIGURATION_SET": "spark-live",
        "SPARK__MAIL__SES__INSTANCE_ID": INSTANCE_ID,
        # Every boto3 client reaches the stub, with synthetic credentials: never AWS.
        "AWS_ENDPOINT_URL": "http://aws-stub:4566",
        "AWS_ACCESS_KEY_ID": "AKIAEXAMPLESTUBONLY",
        "AWS_SECRET_ACCESS_KEY": "stub-secret-dev-only",
        "AWS_EC2_METADATA_DISABLED": "true",
    }


def _ready(url: str, timeout: float = 600.0) -> None:
    def ready() -> bool:
        try:
            return bool(httpx.get(url + "/loading/api/status", timeout=5).json().get("ready"))
        except (httpx.HTTPError, ValueError):
            return False

    wait_for(ready, timeout, f"{url} ready", every=3)


def start(stack: Stack) -> Managed:
    """The managed instance, built from nothing, and the stub holding the documents."""
    web_port, aws_port = _ports(stack)
    folder = Path(stack.state["sandbox"]) / "live" / "plans"
    folder.mkdir(parents=True, exist_ok=True)
    env_file = folder / "plans.env"
    env_file.write_text(
        "".join(f"{k}={v}\n" for k, v in _settings(stack, web_port).items()),
        encoding="utf-8",
        newline="\n",
    )
    managed = Managed(
        stack,
        f"http://127.0.0.1:{web_port}",
        f"http://127.0.0.1:{aws_port}",
        {
            "PLANS_ENV_FILE": str(env_file),
            "PLANS_TOOLS": str(HERE),
            "PLANS_WEB_PORT": str(web_port),
            "PLANS_AWS_PORT": str(aws_port),
        },
    )
    stop(managed)
    _drop_database(stack)
    managed.compose("up", "-d", "--no-deps", "aws-stub")
    wait_for(
        lambda: _answers(managed.aws_url + "/_aws/state"),
        120,
        "the AWS stub answering",
        every=1,
    )
    managed.put_documents(json.dumps(rates()), json.dumps(client()))
    managed.compose("up", "--no-deps", "managed-db")
    # The SES external id is a secret in the instance's own konfig store (as up stores
    # the stack's own secrets), written before bootstrap checks the locked keys.
    managed.compose(
        "run",
        "--rm",
        "-T",
        "--no-deps",
        "--entrypoint",
        "python",
        "managed-migrate",
        "-I",
        "/opt/spark-live/set_secret.py",
        "mail_ses_external_id",
        stdin=EXTERNAL_ID + "\n",
    )
    try:
        managed.compose("up", "-d", "--no-deps", "managed-migrate", "managed-web", "managed-worker")
        wait_for(
            lambda: _exited(managed, "managed-migrate"),
            600,
            "managed bootstrap to finish",
            every=2,
        )
    except AssertionError:
        print(managed.compose("logs", "--no-color", "managed-migrate", check=False))
        raise
    code = managed.compose("ps", "-a", "--format", "{{.ExitCode}}", "managed-migrate").strip()
    assert code == "0", managed.compose("logs", "--no-color", "managed-migrate", check=False)
    managed.compose("up", "-d", "--no-deps", "managed-web", "managed-worker")
    _ready(managed.base_url)
    return managed


def _drop_database(stack: Stack) -> None:
    import psycopg

    with psycopg.connect(stack.state["postgres_url"], autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {DATABASE} WITH (FORCE)")


def _answers(url: str) -> bool:
    try:
        return httpx.get(url, timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


def _exited(managed: Managed, service: str) -> bool:
    state = managed.compose("ps", "-a", "--format", "{{.State}}", service, check=False)
    return "exited" in state


def stop(managed: Managed) -> None:
    """Remove the managed services, their volumes and the stub (the stack stays)."""
    managed.compose("rm", "-f", "-s", "-v", *SERVICES, check=False)
    project = managed.stack.state["project"]
    for volume in ("managed-data", "managed-files"):
        subprocess.run(
            ["docker", "volume", "rm", "-f", f"{project}_{volume}"],
            capture_output=True,
            check=False,
        )


# -- People -------------------------------------------------------------------------------------

_LINK = re.compile(r"(http://127\.0\.0\.1:\d+/auth/invitation\?token=[A-Za-z0-9_\-\.%=]+)")


def invitation_link(managed: Managed, email: str, after: float = 0.0) -> str:
    def found() -> str | None:
        for mail in reversed(managed.emails(to=email)):
            match = _LINK.search(mail["text"])
            if match and mail["at"] >= after - 5:
                return match.group(1)
        return None

    link: str = wait_for(found, 120, f"an invitation to {email} through SES")
    return link


def accept(managed: Managed, link: str) -> Person:
    """Accept an invitation on the managed instance; signed in, with a TOTP key."""
    assert link.startswith(managed.base_url + "/auth/invitation?token="), link
    password = new_password()
    browser = Browser(managed.base_url)
    page = browser.navigate(link[len(managed.base_url) :])
    assert page.status_code == 200, page.text[:2000]
    token = re.search(r'name="token" value="([^"]+)"', page.text)
    assert token, page.text[:2000]
    done = browser.submit(
        "/auth/invitation",
        page,
        token=token.group(1),
        password=password,
        confirm=password,
    )
    assert done.status_code == 303, done.text[:2000]
    secret = browser.finish_challenge(done, None)
    email = re.search(r"[\w.+-]+@example\.com", link) or None
    session = browser.adopt_session()
    return Person(
        str(session.get("email") or (email.group(0) if email else "")),
        password,
        browser,
        secret,
        session,
    )


def invite(managed: Managed, admin: Person, email: str, *roles: str) -> Person:
    """Invite ``email`` on the managed instance; the mail goes out through SES."""
    page = admin.browser.navigate("/admin/invitations")
    assert page.status_code == 200, page.text[:2000]
    sent_at = time.time()
    resp = admin.browser.submit(
        "/admin/invitations",
        page,
        email=email,
        display_name=email.split("@")[0],
        method="password_and_sso",
        roles=list(roles),
    )
    assert resp.status_code == 200, resp.text[:2000]
    return accept(managed, invitation_link(managed, email, after=sent_at))
