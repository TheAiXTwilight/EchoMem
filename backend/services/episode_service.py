"""Runtime maintenance for deterministic encrypted episodes."""

from __future__ import annotations

from typing import Any

from .daily_summary import DailySummaryService
from .episode_builder import EpisodeCoordinator
from ..storage.crypto import Vault, vault
from ..storage.db import Database, db


class EpisodeService:
    def __init__(
        self,
        *,
        database: Database = db,
        vault: Vault = vault,
        max_gap_s: float = 300.0,
    ) -> None:
        self._coordinator = EpisodeCoordinator(
            database=database,
            vault=vault,
            max_gap_s=max_gap_s,
        )
        self._summaries = DailySummaryService(
            database=database,
            vault=vault,
        )

    def rebuild_day(self, day: str) -> dict[str, Any]:
        """Atomically rebuild one affected day."""
        planned = self._coordinator.rebuild_day(day)
        summary_result = self._summaries.rebuild_day(day)

        return {
            "day": day,
            "episodes": len(planned),
            "memberships": sum(
                len(episode.memory_ids)
                for episode in planned
            ),
            "summary_categories": int(
                summary_result["categories"]
            ),
        }


episode_service = EpisodeService()
