"""Encrypted deterministic daily activity summaries."""

from __future__ import annotations

import time
from collections import defaultdict
from typing import Any

from ..storage.crypto import Vault, vault
from ..storage.db import Database, db


class DailySummaryService:
    def __init__(
        self,
        *,
        database: Database = db,
        vault: Vault = vault,
    ) -> None:
        self._database = database
        self._vault = vault

    def rebuild_day(self, day: str) -> dict[str, Any]:
        """Replace one day's summaries after all encryption succeeds."""
        if not str(day or "").strip():
            raise ValueError("day must not be empty")

        episodes = self._database.list_episodes(
            day=day,
            limit=5000,
        )
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)

        for episode in episodes:
            grouped[
                str(episode.get("content_type") or "other")
            ].append(episode)

        now = time.time()
        prepared: list[dict[str, Any]] = []

        for category in sorted(grouped):
            category_episodes = grouped[category]
            memory_count = 0

            for episode in category_episodes:
                memory_count += int(
                    self._database.query(
                        """
                        SELECT COUNT(*) AS n
                        FROM episode_memories
                        WHERE episode_id = ?
                        """,
                        (episode["id"],),
                    )[0]["n"]
                )

            episode_count = len(category_episodes)
            episode_noun = (
                "episode"
                if episode_count == 1
                else "episodes"
            )
            capture_noun = (
                "capture"
                if memory_count == 1
                else "captures"
            )
            summary = (
                f"{episode_count} {category} {episode_noun} "
                f"from {memory_count} retained {capture_noun}."
            )

            # Encrypt every summary before deleting the existing day.
            summary_blob = self._vault.encrypt_text(summary)

            prepared.append(
                {
                    "day": day,
                    "category": category,
                    "summary_blob": summary_blob,
                    "episode_count": episode_count,
                    "memory_count": memory_count,
                    "created_at": now,
                    "updated_at": now,
                }
            )

        self._database.replace_daily_summaries(
            day=day,
            summaries=prepared,
        )

        return {
            "day": day,
            "categories": len(prepared),
            "episodes": sum(
                row["episode_count"]
                for row in prepared
            ),
            "memories": sum(
                row["memory_count"]
                for row in prepared
            ),
        }


daily_summary_service = DailySummaryService()
