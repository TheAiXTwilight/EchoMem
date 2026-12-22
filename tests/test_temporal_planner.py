from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from backend.retrieval.query_planner import TemporalPlanner


ZONE = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 16, 15, 30, tzinfo=ZONE)


def _dates(query: str) -> tuple[str | None, str | None, bool]:
    scope = TemporalPlanner().parse(query, now=NOW)
    return (
        scope.start_day,
        scope.end_day,
        scope.explicit,
    )


def test_today() -> None:
    assert _dates("What was I browsing today?") == (
        "2026-12-16",
        "2026-12-16",
        True,
    )


def test_yesterday() -> None:
    assert _dates("What did I do yesterday?") == (
        "2026-12-15",
        "2026-12-15",
        True,
    )


def test_numeric_days_ago() -> None:
    assert _dates("What was I browsing 3 days ago?") == (
        "2026-12-13",
        "2026-12-13",
        True,
    )


def test_word_days_ago() -> None:
    assert _dates("What was I browsing three days ago?") == (
        "2026-12-13",
        "2026-12-13",
        True,
    )


def test_ambiguous_relative_day_range() -> None:
    assert _dates(
        "What did Alice and I discuss four or five days ago?"
    ) == (
        "2026-12-11",
        "2026-12-12",
        True,
    )


def test_explicit_iso_date() -> None:
    assert _dates("What happened on 2026-10-13?") == (
        "2026-10-13",
        "2026-10-13",
        True,
    )


def test_explicit_text_date() -> None:
    assert _dates("What happened on October 13, 2026?") == (
        "2026-10-13",
        "2026-10-13",
        True,
    )


def test_this_week() -> None:
    assert _dates("What did I work on this week?") == (
        "2026-12-14",
        "2026-12-16",
        True,
    )


def test_last_week() -> None:
    assert _dates("What did I browse last week?") == (
        "2026-12-07",
        "2026-12-13",
        True,
    )


def test_this_month() -> None:
    assert _dates("Summarize this month") == (
        "2026-12-01",
        "2026-12-16",
        True,
    )


def test_last_month() -> None:
    assert _dates("What happened last month?") == (
        "2026-11-01",
        "2026-11-30",
        True,
    )


def test_no_date_means_full_retained_history() -> None:
    assert _dates("When did I talk with Alice?") == (
        None,
        None,
        False,
    )


def test_future_relative_date_is_not_invented() -> None:
    scope = TemporalPlanner().parse(
        "What will I browse tomorrow?",
        now=NOW,
    )

    assert scope.start_day is None
    assert scope.end_day is None
    assert scope.explicit is False


def test_explicit_iso_range() -> None:
    assert _dates(
        "What did I browse from 2026-10-01 to 2026-10-13?"
    ) == (
        "2026-10-01",
        "2026-10-13",
        True,
    )


def test_explicit_iso_between_range() -> None:
    assert _dates(
        "What happened between 2026-10-02 and 2026-10-13?"
    ) == (
        "2026-10-02",
        "2026-10-13",
        True,
    )


def test_past_seven_days_includes_today() -> None:
    assert _dates("What did I work on in the past 7 days?") == (
        "2026-12-10",
        "2026-12-16",
        True,
    )


def test_last_thirty_days_includes_today() -> None:
    assert _dates("Summarize the last thirty days") == (
        "2026-11-17",
        "2026-12-16",
        True,
    )


def test_reversed_explicit_range_is_normalized() -> None:
    assert _dates(
        "What happened from 2026-10-13 to 2026-10-01?"
    ) == (
        "2026-10-01",
        "2026-10-13",
        True,
    )


def test_future_explicit_range_is_not_used() -> None:
    assert _dates(
        "What happens from 2027-01-01 to 2027-01-10?"
    ) == (
        None,
        None,
        False,
    )
