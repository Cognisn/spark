"""Synthetic managed plan documents for the spark.plans tests.

Every value here is made up: the model ids name no real model, the prices are no
provider's price list, and the account ids are AWS's documentation examples.
"""

from __future__ import annotations

import copy
import json
from typing import Any

#: Documentation account ids (AWS's own examples).
SHARED_ACCOUNT = "111122223333"
CLIENT_ACCOUNT = "444455556666"

RATES_ARN = (
    f"arn:aws:secretsmanager:ap-southeast-2:{SHARED_ACCOUNT}:secret:example/plans/rates-AbCdEf"
)
CLIENT_ARN = (
    f"arn:aws:secretsmanager:ap-southeast-2:{SHARED_ACCOUNT}:secret:example/plans/client-c01-GhIjKl"
)
CLIENT_ID = "c01"
REGION = "ap-southeast-2"

MODEL_A = "example.model-a-v1:0"
MODEL_B = "example.model-b-v1:0"


def price(
    model: str = MODEL_A,
    profile: str = "in_region",
    region: str = REGION,
    *,
    input: str = "2.5",
    output: str = "12.5",
    cache_read: str = "0.25",
    cache_write: str = "3.125",
) -> dict[str, str]:
    return {
        "model": model,
        "profile": profile,
        "region": region,
        "input": input,
        "output": output,
        "cache_read": cache_read,
        "cache_write": cache_write,
    }


def rates_doc(**changes: Any) -> dict[str, Any]:
    """A valid shared rate document, with top-level ``changes`` applied."""
    doc: dict[str, Any] = {
        "schema_version": 1,
        "kind": "spark-plans-rates",
        "effective_from": "2026-01-01",
        "usd_aud": "1.5",
        "buffer": "0.05",
        "margin": "0.2",
        "prices": [
            price(),
            price(profile="geographic", input="2.75", output="13.75"),
            price(profile="global", input="2.4", output="12"),
            price(MODEL_B, input="0.8", output="4", cache_read="0.08", cache_write="1"),
        ],
        "catalogue": {
            "plans": [
                {
                    "id": "starter-aud",
                    "name": "Starter",
                    "currency": "AUD",
                    "amount": "500",
                },
                {
                    "id": "starter-usd",
                    "name": "Starter",
                    "currency": "USD",
                    "amount": "350",
                },
                {"id": "team-aud", "name": "Team", "currency": "AUD", "amount": "2000"},
            ],
            "top_ups": [
                {"id": "topup-100-aud", "currency": "AUD", "amount": "100"},
                {"id": "topup-100-usd", "currency": "USD", "amount": "100"},
            ],
        },
    }
    doc.update(changes)
    return doc


def client_doc(**changes: Any) -> dict[str, Any]:
    """A valid per-client document, with top-level ``changes`` applied."""
    doc: dict[str, Any] = {
        "schema_version": 1,
        "kind": "spark-plans-client",
        "client_id": CLIENT_ID,
        "effective_from": "2026-01-01",
        "plan": {"currency": "AUD", "amount": "500"},
        "top_ups": {},
        "negotiated": [],
        "hidden": [],
        "overrides": {},
    }
    doc.update(changes)
    return doc


def text(doc: dict[str, Any]) -> str:
    return json.dumps(doc)


def deep(doc: dict[str, Any]) -> dict[str, Any]:
    return copy.deepcopy(doc)
