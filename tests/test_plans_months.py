"""The plan month (MP8): the calendar month in Australia/Sydney, not the UTC month."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from spark.database.usage import period_of
from spark.plans import months


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


class TestPlanMonth:
    def test_mid_month(self) -> None:
        assert months.plan_month(utc(2026, 5, 15, 3)) == "2026-05"

    def test_the_sydney_month_turns_while_the_utc_month_has_not(self) -> None:
        # 1 March 2026 00:30 in Sydney (daylight time, +11) is 28 February 13:30 UTC.
        at = utc(2026, 2, 28, 13, 30)
        assert months.plan_month(at) == "2026-03"
        assert period_of(at) == "2026-02"  # credit allowances keep the UTC month

    def test_the_last_minute_of_a_sydney_month(self) -> None:
        # 31 July 2026 23:59 in Sydney (standard time, +10) is 13:59 UTC.
        assert months.plan_month(utc(2026, 7, 31, 13, 59)) == "2026-07"
        assert months.plan_month(utc(2026, 7, 31, 14, 0)) == "2026-08"

    def test_new_year(self) -> None:
        assert months.plan_month(utc(2026, 12, 31, 12, 59)) == "2026-12"
        assert months.plan_month(utc(2026, 12, 31, 13, 0)) == "2027-01"

    def test_any_offset_is_accepted(self) -> None:
        at = datetime(2026, 3, 31, 9, 0, tzinfo=timezone(timedelta(hours=-5)))
        assert months.plan_month(at) == "2026-04"  # 14:00 UTC is 01:00 on 1 April in Sydney

    def test_a_naive_time_is_refused(self) -> None:
        with pytest.raises(ValueError):
            months.plan_month(datetime(2026, 5, 1))


class TestBounds:
    def test_a_month_in_daylight_time_starts_at_plus_eleven(self) -> None:
        start, end = months.month_bounds("2026-01")
        assert start == utc(2025, 12, 31, 13)
        assert end == utc(2026, 1, 31, 13)

    def test_the_month_daylight_time_ends_is_an_hour_longer(self) -> None:
        # Daylight time ends on 5 April 2026: April starts at +11 and ends at +10.
        start, end = months.month_bounds("2026-04")
        assert start == utc(2026, 3, 31, 13)
        assert end == utc(2026, 4, 30, 14)
        assert end - start == timedelta(days=30, hours=1)

    def test_the_month_daylight_time_starts_is_an_hour_shorter(self) -> None:
        # Daylight time starts on 4 October 2026.
        start, end = months.month_bounds("2026-10")
        assert start == utc(2026, 9, 30, 14)
        assert end == utc(2026, 10, 31, 13)
        assert end - start == timedelta(days=30, hours=23)

    def test_bounds_and_plan_month_agree_at_every_edge(self) -> None:
        for month in ("2026-03", "2026-04", "2026-10", "2026-12"):
            start, end = months.month_bounds(month)
            assert months.plan_month(start) == month
            assert months.plan_month(end - timedelta(microseconds=1)) == month
            assert months.plan_month(end) == months.next_month(month)

    @pytest.mark.parametrize("bad", ["2026-13", "2026-1", "26-01", "", "2026-00"])
    def test_a_bad_month_is_refused(self, bad: str) -> None:
        with pytest.raises(ValueError):
            months.month_bounds(bad)


class TestHelpers:
    def test_next_month(self) -> None:
        assert months.next_month("2026-12") == "2027-01"
        assert months.next_month("2026-04") == "2026-05"

    def test_first_day(self) -> None:
        assert months.first_day("2026-04") == date(2026, 4, 1)

    def test_sydney_date(self) -> None:
        assert months.sydney_date(utc(2026, 2, 28, 13, 30)) == date(2026, 3, 1)
