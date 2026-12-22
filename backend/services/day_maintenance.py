"""Process queued episode and summary rebuilds for changed days."""

from __future__ import annotations

from typing import Any

from .episode_service import EpisodeService, episode_service
from ..storage.crypto import Vault, VaultLockedError, vault
from ..storage.db import Database, db


class DayMaintenanceService:
    def __init__(
        self,
        *,
        database: Database = db,
        vault: Vault = vault,
        episodes: EpisodeService = episode_service,
    ) -> None:
        self._database = database
        self._vault = vault
        self._episodes = episodes

    def process_pending(self) -> dict[str, int]:
        if not self._vault.is_unlocked:
            raise VaultLockedError(
                "vault must be unlocked for day maintenance"
            )

        rows = self._database.list_day_maintenance(
            limit=10000
        )
        completed = 0
        failed = 0

        for row in rows:
            day = str(row["day"])

            try:
                self._episodes.rebuild_day(day)
                self._database.clear_day_maintenance(
                    day
                )
                completed += 1
            except Exception as exc:
                self._database.mark_day_maintenance_failed(
                    day,
                    error_type=type(exc).__name__,
                )
                failed += 1

        return {
            "queued": len(rows),
            "completed": completed,
            "failed": failed,
            "remaining": len(
                self._database.list_day_maintenance(
                    limit=10000
                )
            ),
        }


day_maintenance_service = DayMaintenanceService()
