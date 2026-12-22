from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from backend.retrieval.query_planner import QueryPlanner


NOW = datetime(
    2026,
    12,
    16,
    15,
    30,
    tzinfo=ZoneInfo("Asia/Kolkata"),
)


def _plan(query: str):
    return QueryPlanner().plan(query, now=NOW)


def test_browsing_query_routes_without_inventing_app() -> None:
    plan = _plan(
        "What was I browsing three days ago?"
    )

    assert plan.temporal.start_day == "2026-12-13"
    assert plan.temporal.end_day == "2026-12-13"
    assert plan.content_type == "browsing"
    assert plan.app is None
    assert plan.entities == ()


def test_explicit_browser_is_routed() -> None:
    plan = _plan(
        "What did I view in Safari yesterday?"
    )

    assert plan.content_type == "browsing"
    assert plan.app == "Safari"


def test_talk_with_person_uses_user_supplied_candidate() -> None:
    plan = _plan("When did I talk with Alice?")

    assert plan.content_type == "chat"
    assert plan.entities == (
        ("person", "Alice"),
    )
    assert plan.temporal.explicit is False


def test_discussion_range_routes_person_and_dates() -> None:
    plan = _plan(
        "What did Alice and I discuss four or five days ago?"
    )

    assert plan.content_type == "chat"
    assert plan.entities == (
        ("person", "Alice"),
    )
    assert plan.temporal.start_day == "2026-12-11"
    assert plan.temporal.end_day == "2026-12-12"


def test_email_query_routes_email_and_outlook() -> None:
    plan = _plan(
        "What email did I read in Outlook last week?"
    )

    assert plan.content_type == "email"
    assert plan.app == "Microsoft Outlook"


def test_code_and_terminal_queries_route_separately() -> None:
    code = _plan(
        "What code was I editing in VS Code today?"
    )
    terminal = _plan(
        "What command did I run in Terminal today?"
    )

    assert code.content_type == "code"
    assert code.app == "Visual Studio Code"
    assert terminal.content_type == "terminal"
    assert terminal.app == "Terminal"


def test_document_query_does_not_invent_entity() -> None:
    plan = _plan(
        "Which document was open in Microsoft Word?"
    )

    assert plan.content_type == "document"
    assert plan.app == "Microsoft Word"
    assert plan.entities == ()


def test_unknown_query_remains_unconstrained() -> None:
    plan = _plan("What was I doing?")

    assert plan.content_type is None
    assert plan.app is None
    assert plan.entities == ()
    assert plan.temporal.explicit is False


def test_common_words_are_not_person_candidates() -> None:
    for query in (
        "Who did I talk with yesterday?",
        "What did I discuss today?",
        "When did I chat with someone?",
    ):
        assert _plan(query).entities == ()
