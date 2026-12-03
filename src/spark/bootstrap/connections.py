"""The Amazon Bedrock connection ``spark bootstrap`` adds (server mode).

On AWS a deployment calls Bedrock through the task's IAM role: a Bedrock connection
whose authentication is conduit's ``credential_chain`` holds no key and no
``secret://`` reference, because boto3's default chain finds the role's credentials.
When ``bootstrap.bedrock.region`` is set, bootstrap adds that connection so a fresh
deployment can answer without an administrator adding one first.

The rule, once only and never against an administrator:

* the connection is ``aws-bedrock`` (the id the 0.2 upgrade also uses);
* if a connection with that id exists, in any state, nothing changes;
* bootstrap records that it has dealt with the id (an instance setting row,
  :data:`MARKER`), whether it created the connection or found one. A connection that
  is missing while that record exists was deleted by an administrator, so it is not
  added again;
* an instance whose bootstrap ran before this setting existed has no record and no
  connection, so the next run adds it.

``bootstrap.bedrock.residency_regions`` set the residency policy's Regions and the
connection's Bedrock processing choice (conduit's ``processing``, without
``allow_global``); a Region conduit refuses fails bootstrap with conduit's reason.

``bootstrap.bedrock.models`` curates the connection from the start: when it is set, the
connection is created with a model row for each listed id (enabled, standard tier), and a
curated connection offers only its enabled rows (:meth:`ConnectionRuntime._offered`), so
every other model, listed by the service now or later, is off until an administrator
enables it. The ids are checked for form only (discovery may not have run yet); one the
service does not list, or the residency policy refuses, stays stored and is not offered,
and the Models dialog shows it with the reason. The rows are written with the connection
and the marker in one transaction, so a deployment is never left half curated.

``bootstrap.bedrock.managed`` (MP14) makes the deployment own the connection instead:
every run makes it match the seed. The connection is created if it is missing (even
when an administrator deleted it earlier), its settings and residency are set from the
seed and it is marked managed, so its credentials, Region, residency and processing
are locked for everyone and it cannot be deleted; its name, enabled state, models,
metering and assignments stay with client administrators. A run without ``managed``
clears the flag and leaves the connection as it is. Cognisn's default metering is
then set once from the plan rates (:mod:`spark.bootstrap.metering`).

The connection is built and validated by :mod:`spark.connections.model`, saved through
:class:`spark.connections.store.DatabaseConnectionStore`, and audited as the Connections
page audits a created connection (names and kinds only), attributed to bootstrap.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Final, Literal

from conduit import ProviderRegistry, SecretRef
from conduit.core.residency import ResidencyPolicy, ResidencyScope
from pydantic import SecretStr

from spark.bootstrap.settings import BedrockSeed
from spark.connections.model import (
    Connection,
    ConnectionModel,
    default_residency,
    validate,
)
from spark.connections.runtime import production_factories
from spark.connections.store import DatabaseConnectionStore
from spark.db.dialect import upsert
from spark.db.engine import Database
from spark.instance_settings.registry import BOOTSTRAP_BEDROCK_MARKER

__all__ = ["CONNECTION_ID", "MARKER", "build", "seed_bedrock"]

#: The id of the connection bootstrap adds.
CONNECTION_ID: Final = "aws-bedrock"
#: The instance settings row that records bootstrap has dealt with :data:`CONNECTION_ID`.
#: It is not a setting: the registry declares it as internal, and only bootstrap writes it.
MARKER: Final = BOOTSTRAP_BEDROCK_MARKER

#: ``created`` (added now), ``exists`` (one was there, left alone), ``declined`` (an
#: administrator deleted it earlier, not added again), ``managed`` (an existing one made
#: to match a managed seed), ``unmanaged`` (the managed flag cleared).
Result = Literal["created", "exists", "declined", "managed", "unmanaged"]

_MARKER_UPSERT = upsert("instance_settings", ["key", "value", "updated_at", "updated_by"], ["key"])


class _NoSecrets:
    """The connection holds no secret reference; validation never resolves one."""

    async def resolve(self, ref: SecretRef) -> SecretStr:
        raise LookupError("a bootstrapped Bedrock connection holds no secret reference")


def build(seed: BedrockSeed) -> Connection:
    """The connection ``seed`` describes: task role credentials, enabled."""
    settings: dict[str, Any] = {
        "kind": "bedrock",
        "region": seed.region,
        "auth": {"mode": "credential_chain"},
    }
    if seed.residency_regions is None:
        residency = default_residency(settings)
    else:
        # The Regions are also the connection's Bedrock processing choice (conduit 0.1.0):
        # conduit holds every model to them as well as to the residency policy, and refuses a
        # Region its bedrock-runtime endpoint does not serve.
        settings["processing"] = {
            "regions": sorted(seed.residency_regions),
            "allow_global": False,
        }
        residency = ResidencyPolicy(
            scopes=frozenset(
                {ResidencyScope.LOCAL, ResidencyScope.IN_REGION, ResidencyScope.CROSS_REGION}
            ),
            regions=frozenset(seed.residency_regions),
        )
    return Connection(CONNECTION_ID, seed.name, settings, residency, True, managed=seed.managed)


def _fields(settings: Mapping[str, Any], path: str = "") -> list[str]:
    names: list[str] = []
    for key, value in settings.items():
        dotted = f"{path}.{key}" if path else str(key)
        names.extend(_fields(value, dotted) if isinstance(value, Mapping) else [dotted])
    return names


def _flat(settings: Mapping[str, Any], path: str = "") -> dict[str, Any]:
    found: dict[str, Any] = {}
    for key, value in settings.items():
        dotted = f"{path}.{key}" if path else str(key)
        if isinstance(value, Mapping):
            found.update(_flat(value, dotted))
        else:
            found[dotted] = json.dumps(value, sort_keys=True, default=str)
    return found


async def _mark(database: Database, actor: str) -> None:
    await database.execute(
        _MARKER_UPSERT, (MARKER, json.dumps(True), datetime.now(UTC).isoformat(), actor)
    )


async def _manage(
    database: Database, existing: Connection, seed: BedrockSeed, *, actor: str
) -> Result:
    """Make an existing connection match a managed seed (or clear the flag); audited."""
    from spark.identity import audit

    if seed.managed:
        wanted = build(seed)
        after = Connection(
            existing.id,
            existing.name,
            wanted.settings,
            wanted.residency,
            existing.enabled,
            managed=True,
        )
        registry = ProviderRegistry(secrets=_NoSecrets(), factories=production_factories())
        validate(after, registry)
    else:
        after = Connection(
            existing.id,
            existing.name,
            existing.settings,
            existing.residency,
            existing.enabled,
            managed=False,
        )
    if after.fingerprint() == existing.fingerprint() and after.managed == existing.managed:
        return "exists"
    before_flat, after_flat = _flat(existing.settings), _flat(after.settings)
    changed = sorted(
        k for k in before_flat.keys() | after_flat.keys() if before_flat.get(k) != after_flat.get(k)
    )
    if existing.residency != after.residency:
        changed.append("residency")
    if existing.managed != after.managed:
        changed.append("managed")
    await DatabaseConnectionStore(database).save_connection(after, deployment=True)
    change: Result = "managed" if seed.managed else "unmanaged"
    await audit.emit(
        audit.SETTING_CHANGED,
        actor=actor,
        resource_type="connection",
        resource_id=existing.id,
        details={"connection_id": existing.id, "change": change, "fields": changed},
    )
    return change


async def seed_bedrock(
    database: Database,
    seed: BedrockSeed,
    *,
    actor: str,
    plan_source: Any = None,
) -> Result:
    """Add the Bedrock connection unless it exists or an administrator removed it; with a
    managed seed, make it the deployment's (see the module).

    Raises :class:`spark.connections.model.ConnectionInvalid` if conduit refuses the
    settings (nothing is written then). ``plan_source`` replaces Secrets Manager for the
    default metering (tests).
    """
    result = await _seed(database, seed, actor=actor)
    if seed.managed and result != "declined":
        from spark.bootstrap.metering import apply_default_metering

        await apply_default_metering(database, CONNECTION_ID, seed, source=plan_source)
    return result


async def _seed(database: Database, seed: BedrockSeed, *, actor: str) -> Result:
    from spark.identity import audit

    store = DatabaseConnectionStore(database)
    marked = await database.fetch_value("SELECT 1 FROM instance_settings WHERE key = ?", (MARKER,))
    existing = await store.get_connection(CONNECTION_ID)
    if existing is not None:
        if marked is None:
            await _mark(database, actor)
        if seed.managed or existing.managed:
            return await _manage(database, existing, seed, actor=actor)
        return "exists"
    if marked is not None and not seed.managed:
        return "declined"
    connection = build(seed)
    registry = ProviderRegistry(secrets=_NoSecrets(), factories=production_factories())
    validate(connection, registry)
    async with database.transaction() as conn:
        unit = DatabaseConnectionStore(conn)
        await unit.save_connection(connection, deployment=True)
        for model_id in seed.models or ():
            await unit.save_model(ConnectionModel(connection.id, model_id))
        await conn.execute(
            _MARKER_UPSERT, (MARKER, json.dumps(True), datetime.now(UTC).isoformat(), actor)
        )
    details: dict[str, Any] = {
        "connection_id": connection.id,
        "change": "created",
        "fields": sorted([*_fields(connection.settings), "name", "residency"]),
    }
    if seed.models is not None:
        details["models"] = list(seed.models)
    if seed.managed:
        details["managed"] = True
    await audit.emit(
        audit.SETTING_CHANGED,
        actor=actor,
        resource_type="connection",
        resource_id=connection.id,
        details=details,
    )
    return "created"
