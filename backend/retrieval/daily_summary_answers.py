"""Deterministic answers from encrypted daily-summary metadata."""

from __future__ import annotations

from collections import defaultdict
from datetime import date

from .daily_summary_retriever import DailySummaryResult


def deterministic_summary_answer(
    result: DailySummaryResult,
) -> tuple[str, dict[str, object]] | None:
    if not result.applicable:
        return None

    if not result.hits:
        return (
            "I could not find retained activity for that overview.",
            {
                "engine": "daily-summary",
                "evidence_count": 0,
            },
        )

    totals: dict[str, list[int]] = defaultdict(
        lambda: [0, 0]
    )

    for hit in result.hits:
        totals[hit.category][0] += hit.episode_count
        totals[hit.category][1] += hit.memory_count

    parts = []
    for category in sorted(totals):
        episodes, memories = totals[category]
        episode_word = (
            "episode" if episodes == 1 else "episodes"
        )
        capture_word = (
            "capture" if memories == 1 else "captures"
        )
        parts.append(
            f"{episodes} {category} {episode_word} "
            f"from {memories} retained {capture_word}"
        )

    first_day = _display_day(result.hits[0].day)
    last_day = _display_day(result.hits[-1].day)

    if first_day == last_day:
        prefix = f"On {first_day}, I found "
    else:
        prefix = (
            f"From {first_day} to {last_day}, I found "
        )

    return (
        prefix + "; ".join(parts) + ".",
        {
            "engine": "daily-summary",
            "evidence_count": len(result.hits),
            "category_count": len(totals),
        },
    )


def _display_day(value: str) -> str:
    try:
        return date.fromisoformat(value).strftime(
            "%d %b %Y"
        )
    except ValueError:
        return value
