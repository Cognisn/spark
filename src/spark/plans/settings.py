"""Where the plan documents are: three start-up settings, locked by the deployment (MP13).

* ``plans.rates_secret_arn``: the full ARN of the shared rate secret.
* ``plans.client_secret_arn``: the full ARN of this client's secret.
* ``plans.client_id``: the client id the client document must carry.

All three are konfig start-up configuration (never stored in the database, never on
a page). Unset, an instance has no managed plan and nothing here runs. A secret in
another account can only be named by its full ARN (AWS GetSecretValue reference),
and Secrets Manager is regional, so each secret is read in its own ARN's Region:
there is no separate Region setting.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Final

__all__ = [
    "CLIENT_ID",
    "CLIENT_SECRET_ARN",
    "KEYS",
    "RATES_SECRET_ARN",
    "PlanSettings",
    "PlansNotConfigured",
    "SecretArn",
    "parse_arn",
]

RATES_SECRET_ARN: Final = "plans.rates_secret_arn"
CLIENT_SECRET_ARN: Final = "plans.client_secret_arn"
CLIENT_ID: Final = "plans.client_id"
KEYS: Final = (RATES_SECRET_ARN, CLIENT_SECRET_ARN, CLIENT_ID)

_ARN = re.compile(
    r"arn:(aws|aws-cn|aws-us-gov):secretsmanager:([a-z]{2}(?:-[a-z]+)+-[0-9]):([0-9]{12}):"
    r"secret:[A-Za-z0-9/_+=.@-]{1,512}\Z"
)
_CLIENT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")


class PlansNotConfigured(ValueError):
    """The plan settings are incomplete or invalid; the message names the key, never a value."""


@dataclass(frozen=True, slots=True)
class SecretArn:
    """A full Secrets Manager secret ARN and the Region and account it names."""

    arn: str
    region: str
    account: str


def parse_arn(arn: str, key: str = "secret ARN") -> SecretArn:
    """A full Secrets Manager ARN. Raises :class:`PlansNotConfigured` naming ``key``."""
    match = _ARN.match(arn) if isinstance(arn, str) else None
    if match is None:
        raise PlansNotConfigured(f"{key} must be a full Secrets Manager secret ARN")
    return SecretArn(arn=arn, region=match.group(2), account=match.group(3))


@dataclass(frozen=True, slots=True)
class PlanSettings:
    rates: SecretArn
    client: SecretArn
    client_id: str

    @classmethod
    def from_settings(cls, settings: Any) -> PlanSettings | None:
        """The plan settings in konfig's ``settings``, or None when none is set.

        Raises :class:`PlansNotConfigured` when only some are set or one is invalid.
        """
        values: dict[str, str] = {}
        for key in KEYS:
            raw = settings.get(key, None) if settings is not None else None
            if raw is not None and not isinstance(raw, str):
                raise PlansNotConfigured(f"{key} must be text")
            values[key] = (raw or "").strip()
        present = [key for key in KEYS if values[key]]
        if not present:
            return None
        missing = [key for key in KEYS if not values[key]]
        if missing:
            raise PlansNotConfigured("managed plans need " + ", ".join(missing))
        client_id = values[CLIENT_ID]
        if not _CLIENT_ID.match(client_id):
            raise PlansNotConfigured(f"{CLIENT_ID} must be a client id")
        return cls(
            rates=parse_arn(values[RATES_SECRET_ARN], RATES_SECRET_ARN),
            client=parse_arn(values[CLIENT_SECRET_ARN], CLIENT_SECRET_ARN),
            client_id=client_id,
        )
