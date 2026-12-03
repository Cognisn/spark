"""When the plan documents are read: on the active worker only (MP7).

One periodic duty on the worker (:func:`register`), ticking every minute, reads
both documents through one :class:`~spark.plans.reader.PlanReader`:

* on the worker's first tick (start-up, or taking over as the active worker);
* once a day after the last attempt;
* every five minutes while the refresh-soon flag is set
  (:meth:`spark.plans.service.Plans.refresh_soon`; a pending request or the plan at
  100%), until the flag's end passes, when it is cleared.

Each read checks that every enabled model of the managed connection has a price
(:func:`spark.usage.plan.enabled_models`, read on the tick's database).

Web replicas never read Secrets Manager: they read the last good copies from the
database. Only one worker is active at a time (the worker's advisory lock), so one
process refreshes for the whole deployment.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from spark import worker
from spark.database import plans as repo
from spark.db.engine import Executor
from spark.plans.reader import LAST_ATTEMPT, PlanReader, SecretSource
from spark.plans.service import REFRESH_SOON_REASON, REFRESH_SOON_UNTIL
from spark.plans.settings import PlanSettings, PlansNotConfigured

__all__ = ["DAILY", "JOB_NAME", "SOON", "TICK_SECONDS", "PlansRefresh", "register"]

logger = logging.getLogger(__name__)

JOB_NAME: Final = "managed-plan-refresh"
TICK_SECONDS: Final = 60.0
DAILY: Final = timedelta(days=1)
SOON: Final = timedelta(minutes=5)


def _parse(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


#: The enabled models of the managed connection, with its Region, on a database.
ModelsOn = Callable[[Executor], Awaitable[Iterable[tuple[str, str]]]]


class _BoundModels:
    """The reader's enabled-models callable, asking on the database of the current tick."""

    def __init__(self, models_on: ModelsOn) -> None:
        self._models_on = models_on
        self.db: Executor | None = None

    async def __call__(self) -> Iterable[tuple[str, str]]:
        if self.db is None:
            return ()
        return await self._models_on(self.db)


class PlansRefresh:
    """The worker duty: read the documents when they are due."""

    def __init__(
        self,
        reader: PlanReader,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        daily: timedelta = DAILY,
        soon: timedelta = SOON,
        models: _BoundModels | None = None,
    ) -> None:
        self._reader = reader
        self._models = models
        self._clock = clock
        self._daily = daily
        self._soon = soon
        self._started = False

    async def __call__(self, ctx: worker.WorkerContext) -> None:
        await self.tick(ctx.database)

    async def due(self, db: Executor) -> bool:
        """Whether a read is due now (clears a refresh-soon flag whose end has passed)."""
        if not self._started:
            return True
        now = self._clock()
        last = _parse(await repo.get_state(db, LAST_ATTEMPT))
        if last is None or now - last >= self._daily:
            return True
        until = _parse(await repo.get_state(db, REFRESH_SOON_UNTIL))
        if until is None:
            return False
        if now >= until:
            await repo.set_state(db, REFRESH_SOON_UNTIL, None)
            await repo.set_state(db, REFRESH_SOON_REASON, None)
            return False
        return now - last >= self._soon

    async def tick(self, db: Executor) -> bool:
        """Read the documents if due; whether a read was made."""
        if not await self.due(db):
            return False
        self._started = True
        if self._models is not None:
            self._models.db = db
        await self._reader.refresh(db)
        return True


def register(
    settings: Any,
    *,
    source: SecretSource | None = None,
    enabled_models: ModelsOn | None = None,
) -> bool:
    """Register the refresh on the worker when the plan settings are set (idempotent).

    ``enabled_models`` (the managed connection's, :func:`spark.usage.plan.enabled_models`,
    by default) is what every read must find a price for.

    Incomplete or invalid settings are logged (naming the key, never a value) and
    nothing is registered.
    """
    try:
        plan = PlanSettings.from_settings(settings)
    except PlansNotConfigured as exc:
        logger.error("Managed plans are not read: %s", exc)
        return False
    if plan is None:
        return False
    if JOB_NAME in {job.name for job in worker.registered_periodic()}:
        return True
    if enabled_models is None:
        from spark.usage.plan import enabled_models as managed_models

        enabled_models = managed_models
    models = _BoundModels(enabled_models)
    reader = PlanReader(plan, source=source, enabled_models=models)
    worker.register_periodic(JOB_NAME, TICK_SECONDS, PlansRefresh(reader, models=models))
    return True
