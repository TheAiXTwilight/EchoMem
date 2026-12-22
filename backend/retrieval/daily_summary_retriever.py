"""Encrypted overview retrieval for broad retained time ranges."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from .query_planner import QueryPlan, QueryPlanner
from ..storage.crypto import Vault, vault
from ..storage.db import Database, db


@dataclass(frozen=True, slots=True)
class DailySummaryHit:
    day: str
    category: str
    summary: str
    episode_count: int
    memory_count: int


@dataclass(frozen=True, slots=True)
class DailySummaryResult:
    plan: QueryPlan
    hits: tuple[DailySummaryHit, ...]
    applicable: bool


class DailySummaryRetriever:
    def __init__(
        self,
        *,
        database: Database = db,
        vault: Vault = vault,
    ) -> None:
        self._database = database
        self._vault = vault
        self._planner = QueryPlanner()

    def search(
        self,
        query: str,
        *,
        now: datetime | None = None,
    ) -> DailySummaryResult:
        plan = self._planner.plan(
            query,
            now=now,
        )
        applicable = self._is_overview(
            query,
            plan,
        )

        if not applicable:
            return DailySummaryResult(
                plan=plan,
                hits=(),
                applicable=False,
            )

        rows = self._database.search_daily_summaries(
            start_day=plan.temporal.start_day,
            end_day=plan.temporal.end_day,
            category=plan.content_type,
        )

        hits = tuple(
            DailySummaryHit(
                day=str(row["day"]),
                category=str(row["category"]),
                summary=self._vault.decrypt_text(
                    str(row["summary_blob"])
                ),
                episode_count=int(
                    row["episode_count"]
                ),
                memory_count=int(
                    row["memory_count"]
                ),
            )
            for row in rows
        )

        return DailySummaryResult(
            plan=plan,
            hits=hits,
            applicable=True,
        )

    @staticmethod
    def context_for_hits(
        hits: tuple[DailySummaryHit, ...],
    ) -> list[dict[str, Any]]:
        """Return summary evidence without IDs or storage metadata."""
        return [
            {
                "day": hit.day,
                "category": hit.category,
                "summary": hit.summary,
                "episode_count": hit.episode_count,
                "memory_count": hit.memory_count,
            }
            for hit in hits
        ]

    @staticmethod
    def _is_overview(
        query: str,
        plan: QueryPlan,
    ) -> bool:
        cleaned = " ".join(
            str(query or "").casefold().split()
        )
        overview_language = bool(
            re.search(
                r"\b(?:summari[sz]e|summary|overview|"
                r"what did i do|what have i done|"
                r"activity over|history)\b",
                cleaned,
            )
        )
        if not overview_language:
            return False

        start = plan.temporal.start_day
        end = plan.temporal.end_day

        if start is None and end is None:
            return True
        if start is None or end is None:
            return False

        try:
            return (
                date.fromisoformat(end)
                - date.fromisoformat(start)
            ).days >= 1
        except ValueError:
            return False


daily_summary_retriever = DailySummaryRetriever()
