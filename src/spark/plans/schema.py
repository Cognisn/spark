"""The two managed plan documents (MP5, MP6) and their exported JSON Schema (MP20).

Cognisn keeps one shared rate document and one document per client in Secrets
Manager, written by the spark-plans pipeline, whose CI validates them against the
JSON Schema files this module exports to ``docs/schemas/``
(``python -m spark.plans.schema docs/schemas``).

* :class:`RatesDocument` (``kind`` ``spark-plans-rates``): the USD to AUD rate, the
  exchange buffer and the margin, the AWS USD price per million tokens of each
  price key (base model id, inference profile type and calling Region) for the four
  token types, and the plan catalogue (standard plans and top-ups per currency).
* :class:`ClientDocument` (``kind`` ``spark-plans-client``): the client's plan amount
  and currency, top-ups by plan month, negotiated options, hidden catalogue options,
  and overrides of the margin, the buffer or whole price entries.

Every amount, price and rate is a decimal string (``"2.5"``), never a JSON number,
so no value passes through floating point. ``schema_version`` is 1; any other value
is refused. :class:`DocumentInvalid` names a reason code and never a value.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Sequence
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated, Any, Final, Literal

from conduit.providers.bedrock.mapping import PROFILE_PREFIXES
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    ValidationError,
    WithJsonSchema,
    field_validator,
    model_validator,
)

__all__ = [
    "CLIENT_KIND",
    "RATES_KIND",
    "SCHEMA_VERSION",
    "Catalogue",
    "CatalogueOption",
    "ClientDocument",
    "Currency",
    "DocumentInvalid",
    "NamedOption",
    "NegotiatedOption",
    "Overrides",
    "Plan",
    "PriceEntry",
    "Profile",
    "RatesDocument",
    "TopUp",
    "export",
    "json_schema",
    "parse_client",
    "parse_rates",
]

SCHEMA_VERSION: Final = 1
RATES_KIND: Final = "spark-plans-rates"
CLIENT_KIND: Final = "spark-plans-client"

Currency = Literal["AUD", "USD"]
Profile = Literal["in_region", "geographic", "global"]

_DECIMAL_PATTERN: Final = r"^(0|[1-9][0-9]*)(\.[0-9]+)?$"
_DECIMAL = re.compile(_DECIMAL_PATTERN)
_MONTH_PATTERN: Final = r"^[0-9]{4}-(0[1-9]|1[0-2])$"
_REGION_PATTERN: Final = r"^[a-z]{2}(-[a-z]+)+-[0-9]$"
#: A base model id: no inference profile prefix (conduit's PROFILE_PREFIXES, checked again
#: in :meth:`PriceEntry._base_id`, so the exported schema refuses one too).
_MODEL_PATTERN: Final = (
    r"^(?!(" + "|".join(sorted(PROFILE_PREFIXES)) + r")\.)" r"[a-z0-9][a-z0-9._:-]*$"
)
_ID_PATTERN: Final = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"


class DocumentInvalid(ValueError):
    """A plan document was refused. ``reason`` is a code; the message never holds a value."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"plan document refused: {reason}" + (f" ({detail})" if detail else ""))
        self.reason = reason
        self.detail = detail


def _decimal_text(value: object) -> Decimal:
    if not isinstance(value, str) or not _DECIMAL.match(value):
        raise ValueError('must be a decimal string such as "2.5"')
    try:
        return Decimal(value)
    except InvalidOperation:  # pragma: no cover - the pattern admits only decimals
        raise ValueError("must be a decimal string") from None


#: A non-negative decimal written as a string; held as :class:`Decimal`.
Money = Annotated[
    Decimal,
    BeforeValidator(_decimal_text),
    PlainSerializer(lambda d: str(d), return_type=str),
    WithJsonSchema({"type": "string", "pattern": _DECIMAL_PATTERN}),
]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, regex_engine="python-re")


class PriceEntry(_Model):
    """AWS's USD price per million tokens of one price key."""

    model: str = Field(pattern=_MODEL_PATTERN, max_length=200)
    profile: Profile
    region: str = Field(pattern=_REGION_PATTERN)
    input: Money
    output: Money
    cache_read: Money
    cache_write: Money

    @field_validator("model")
    @classmethod
    def _base_id(cls, value: str) -> str:
        prefix, dot, _ = value.partition(".")
        if dot and prefix in PROFILE_PREFIXES:
            raise ValueError("is a base model id, without an inference profile prefix")
        return value

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.model, self.profile, self.region)


def _unique_keys(prices: Sequence[PriceEntry]) -> None:
    seen: set[tuple[str, str, str]] = set()
    for entry in prices:
        if entry.key in seen:
            raise ValueError("a price key (model, profile, region) appears twice")
        seen.add(entry.key)


class CatalogueOption(_Model):
    id: str = Field(pattern=_ID_PATTERN)
    currency: Currency
    amount: Money


class NamedOption(CatalogueOption):
    name: str = Field(min_length=1, max_length=100)


class Catalogue(_Model):
    """Standard plans and top-up amounts, per currency."""

    plans: list[NamedOption] = Field(default_factory=list)
    top_ups: list[CatalogueOption] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_ids(self) -> Catalogue:
        ids = [o.id for o in self.plans] + [o.id for o in self.top_ups]
        if len(ids) != len(set(ids)):
            raise ValueError("a catalogue id appears twice")
        return self


class _Document(_Model):
    schema_version: Literal[1]
    effective_from: date
    #: Set to the document's own effective_from to accept a change beyond the bounds
    #: of the last good copy (x2 or /2).
    large_changes_confirmed: date | None = None


class RatesDocument(_Document):
    """The shared rate document (``kind`` ``spark-plans-rates``)."""

    kind: Literal["spark-plans-rates"]
    usd_aud: Money
    buffer: Money
    margin: Money
    prices: list[PriceEntry] = Field(min_length=1)
    catalogue: Catalogue = Field(default_factory=Catalogue)

    @model_validator(mode="after")
    def _keys(self) -> RatesDocument:
        _unique_keys(self.prices)
        return self


class Plan(_Model):
    currency: Currency
    amount: Money

    @field_validator("amount")
    @classmethod
    def _positive(cls, value: Decimal) -> Decimal:
        if value <= 0:
            raise ValueError("a plan amount is positive")
        return value


class TopUp(_Model):
    amount: Money
    reference: str = Field(min_length=1, max_length=100)


class NegotiatedOption(NamedOption):
    kind: Literal["plan", "top_up"]


class Overrides(_Model):
    """Per-client values that replace the shared ones (a price entry replaces its key)."""

    margin: Money | None = None
    buffer: Money | None = None
    prices: list[PriceEntry] = Field(default_factory=list)

    @model_validator(mode="after")
    def _keys(self) -> Overrides:
        _unique_keys(self.prices)
        return self


class ClientDocument(_Document):
    """One client's plan document (``kind`` ``spark-plans-client``)."""

    kind: Literal["spark-plans-client"]
    client_id: str = Field(pattern=_ID_PATTERN)
    plan: Plan
    top_ups: dict[Annotated[str, Field(pattern=_MONTH_PATTERN)], list[TopUp]] = Field(
        default_factory=dict
    )
    negotiated: list[NegotiatedOption] = Field(default_factory=list)
    hidden: list[Annotated[str, Field(pattern=_ID_PATTERN)]] = Field(default_factory=list)
    overrides: Overrides = Field(default_factory=Overrides)

    @model_validator(mode="after")
    def _unique_negotiated(self) -> ClientDocument:
        ids = [o.id for o in self.negotiated]
        if len(ids) != len(set(ids)):
            raise ValueError("a negotiated option id appears twice")
        return self


def _load(text: str, kind: str) -> dict[str, Any]:
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        raise DocumentInvalid("malformed") from None
    if not isinstance(data, dict):
        raise DocumentInvalid("malformed")
    version = data.get("schema_version")
    if type(version) is not int or version != SCHEMA_VERSION:
        raise DocumentInvalid("schema_version")
    if data.get("kind") != kind:
        raise DocumentInvalid("kind")
    return data


def _fields(exc: ValidationError) -> str:
    """The locations of a validation error's problems, never the input values."""
    locations = sorted({".".join(str(p) for p in error["loc"]) for error in exc.errors()})
    return ", ".join(locations[:10])


def parse_rates(text: str) -> RatesDocument:
    """The shared rate document in ``text``. Raises :class:`DocumentInvalid`."""
    data = _load(text, RATES_KIND)
    try:
        return RatesDocument.model_validate(data)
    except ValidationError as exc:
        raise DocumentInvalid("schema", _fields(exc)) from None


def parse_client(text: str) -> ClientDocument:
    """A client's plan document in ``text``. Raises :class:`DocumentInvalid`."""
    data = _load(text, CLIENT_KIND)
    try:
        return ClientDocument.model_validate(data)
    except ValidationError as exc:
        raise DocumentInvalid("schema", _fields(exc)) from None


#: The exported files, by model.
FILES: Final[dict[str, type[BaseModel]]] = {
    "spark-plans-rates.v1.json": RatesDocument,
    "spark-plans-client.v1.json": ClientDocument,
}


def json_schema(model: type[BaseModel]) -> dict[str, Any]:
    """The JSON Schema (draft 2020-12) spark-plans validates a document against."""
    exported = model.model_json_schema(mode="validation")
    kind = RATES_KIND if model is RatesDocument else CLIENT_KIND
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"https://github.com/Cognisn/spark/docs/schemas/{kind}.v{SCHEMA_VERSION}.json",
        **exported,
    }


def export(folder: Path) -> list[Path]:
    """Write both schema files into ``folder`` (LF line endings); the paths written."""
    folder.mkdir(parents=True, exist_ok=True)
    written = []
    for name, model in FILES.items():
        path = folder / name
        text = json.dumps(json_schema(model), indent=2, sort_keys=True) + "\n"
        with path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        written.append(path)
    return written


def check(paths: Sequence[Path]) -> int:
    """Check documents as SPARK reads them (for spark-plans CI); 0 when all are valid.

    The JSON Schema cannot say that a price key appears once; this does. Prints a
    reason code and field locations per file, never a value.
    """
    failed = 0
    for path in paths:
        text = path.read_text(encoding="utf-8")
        kind = json.loads(text).get("kind") if text.strip().startswith("{") else None
        parser = parse_client if kind == CLIENT_KIND else parse_rates
        try:
            parser(text)
        except DocumentInvalid as exc:
            failed += 1
            print(f"{path}: {exc}")
        else:
            print(f"{path}: ok")
    return 1 if failed else 0


def main(argv: Sequence[str]) -> int:  # pragma: no cover - the command line
    """``export [folder]`` (default docs/schemas) or ``check FILE...``."""
    if argv and argv[0] == "check":
        return check([Path(a) for a in argv[1:]])
    args = list(argv[1:] if argv and argv[0] == "export" else argv)
    for written_path in export(Path(args[0]) if args else Path("docs/schemas")):
        print(written_path)
    return 0


if __name__ == "__main__":  # pragma: no cover - the command line
    raise SystemExit(main(sys.argv[1:]))
