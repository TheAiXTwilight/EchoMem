"""Deterministic answers for exact episode retrieval results."""

from __future__ import annotations

import re
from datetime import date

from .episode_retriever import EpisodeSearchResult


def deterministic_episode_answer(
    question: str,
    result: EpisodeSearchResult,
) -> tuple[str, dict[str, object]] | None:
    """Answer exact time/activity questions without loading Qwen."""
    cleaned = " ".join(
        str(question or "").casefold().split()
    )

    if result.mode == "exact_entity_no_match":
        return (
            "I could not find a retained conversation matching that name.",
            {
                "engine": "episode-metadata",
                "reason": "exact_entity_no_match",
                "evidence_count": 0,
            },
        )

    if not result.hits:
        constrained = (
            result.plan.temporal.explicit
            or result.plan.app is not None
            or result.plan.content_type is not None
            or bool(result.plan.entities)
        )
        if constrained:
            return (
                "I could not find matching activity in the retained captures.",
                {
                    "engine": "episode-metadata",
                    "reason": "no_matching_episode",
                    "evidence_count": 0,
                },
            )
        return None

    # Discussion/content questions need member captions and grounded synthesis.
    if re.search(
        r"\b(?:what|which|summari[sz]e|describe)\b.*"
        r"\b(?:discuss|content|topic|say|said|read|write|wrote)\b",
        cleaned,
    ):
        return None

    hits = result.hits

    if re.search(r"\bwhen\b", cleaned):
        rendered = _render_when(hits[0])
        return (
            rendered,
            {
                "engine": "episode-metadata",
                "field": "time",
                "evidence_count": len(hits),
            },
        )

    if (
        result.plan.temporal.explicit
        or result.plan.content_type is not None
        or result.plan.app is not None
    ):
        rendered = _render_activity(hits[:2])
        return (
            rendered,
            {
                "engine": "episode-metadata",
                "field": "activity",
                "evidence_count": len(hits),
            },
        )

    return None


def _render_when(hit) -> str:
    day = _display_day(hit.day)
    activity = _activity_name(hit.content_type)
    app = hit.app.strip()

    if app:
        return (
            f"I found retained {activity} on {day} "
            f"in {app}."
        )
    return f"I found retained {activity} on {day}."


def _render_activity(hits) -> str:
    parts: list[str] = []

    for hit in hits:
        day = _display_day(hit.day)
        app = hit.app.strip() or "an application"
        title = " ".join(hit.title.split())

        if title:
            parts.append(
                f'{day}: "{title}" in {app}'
            )
        else:
            parts.append(
                f"{day}: {hit.content_type} activity in {app}"
            )

    if len(parts) == 1:
        return "I found " + parts[0] + "."
    return "I found " + "; and ".join(parts) + "."


def _activity_name(content_type: str) -> str:
    names = {
        "browsing": "browsing activity",
        "chat": "conversation activity",
        "code": "coding activity",
        "document": "document activity",
        "email": "email activity",
        "terminal": "terminal activity",
    }
    return names.get(
        content_type,
        "activity",
    )


def _display_day(value: str) -> str:
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return value
    return parsed.strftime("%d %b %Y")
