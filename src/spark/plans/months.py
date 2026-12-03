"""The plan month (MP8): the calendar month in Australia/Sydney, for every client.

Credit allowances keep the UTC month (:func:`spark.database.usage.period_of`); a
managed plan's month turns at midnight in Sydney, ten hours (standard time) or
eleven hours (daylight time) before the UTC month does. Months are ``YYYY-MM``.

The time zone comes from the system's tz database (:mod:`zoneinfo`).
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, time
from typing import Final
from zoneinfo import ZoneInfo

__all__ = [
    "SYDNEY",
    "first_day",
    "month_bounds",
    "next_month",
    "plan_month",
    "sydney_date",
]

SYDNEY: Final = ZoneInfo("Australia/Sydney")
_MONTH = re.compile(r"([0-9]{4})-(0[1-9]|1[0-2])\Z")


def _aware(at: datetime) -> datetime:
    if at.tzinfo is None or at.utcoffset() is None:
        raise ValueError("a time needs its time zone")
    return at


def sydney_date(at: datetime) -> date:
    """The date in Sydney at ``at`` (any aware time)."""
    return _aware(at).astimezone(SYDNEY).date()


def plan_month(at: datetime) -> str:
    """The plan month (``YYYY-MM`` in Sydney) that ``at`` falls in."""
    return _aware(at).astimezone(SYDNEY).strftime("%Y-%m")


def first_day(month: str) -> date:
    """The first day of ``month``. Raises ValueError for anything but ``YYYY-MM``."""
    match = _MONTH.match(month)
    if match is None:
        raise ValueError("a plan month is YYYY-MM")
    return date(int(match.group(1)), int(match.group(2)), 1)


def next_month(month: str) -> str:
    """The plan month after ``month``."""
    day = first_day(month)
    if day.month == 12:
        return f"{day.year + 1:04d}-01"
    return f"{day.year:04d}-{day.month + 1:02d}"


def month_bounds(month: str) -> tuple[datetime, datetime]:
    """When ``month`` starts and ends, in UTC: midnight in Sydney on each first day."""
    start = datetime.combine(first_day(month), time(), tzinfo=SYDNEY)
    end = datetime.combine(first_day(next_month(month)), time(), tzinfo=SYDNEY)
    return start.astimezone(UTC), end.astimezone(UTC)
