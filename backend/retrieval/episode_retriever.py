"""Metadata-first encrypted episode retrieval."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .query_planner import QueryPlan, QueryPlanner
from ..services.entity_index import EntityIndex, entity_index
from ..storage.crypto import Vault, vault
from ..storage.db import Database, db


@dataclass(frozen=True, slots=True)
class EpisodeHit:
    """Internal grounded episode result.

    Internal references are retained for retrieval joins but must never be
    included in assistant-facing answers.
    """

    episode_id: str
    started_ts: float
    ended_ts: float
    day: str
    app: str
    content_type: str
    title: str
    summary: str
    confidence: float
    memory_count: int


@dataclass(frozen=True, slots=True)
class EpisodeSearchResult:
    plan: QueryPlan
    hits: tuple[EpisodeHit, ...]
    mode: str


class EpisodeRetriever:
    def __init__(
        self,
        *,
        database: Database = db,
        vault: Vault = vault,
        entities: EntityIndex = entity_index,
    ) -> None:
        self._database = database
        self._vault = vault
        self._entities = entities
        self._planner = QueryPlanner()

    def search(
        self,
        query: str,
        *,
        now: datetime | None = None,
        limit: int = 100,
    ) -> EpisodeSearchResult:
        plan = self._planner.plan(
            query,
            now=now,
        )

        allowed_episode_ids: set[str] | None = None

        if plan.entities:
            allowed_episode_ids = set()

            for entity_type, value in plan.entities:
                lookup_types = (
                    ("person", "conversation")
                    if entity_type == "person"
                    else (entity_type,)
                )
                matches = []
                for lookup_type in lookup_types:
                    matches.extend(
                        self._entities.find(
                            entity_type=lookup_type,
                            value=value,
                            limit=1000,
                        )
                    )

                direct_ids = {
                    str(match.episode_id)
                    for match in matches
                    if match.episode_id
                }
                memory_ids = [
                    str(match.memory_id)
                    for match in matches
                    if match.memory_id
                ]
                resolved_ids = (
                    self._database
                    .find_episode_ids_for_memories(memory_ids)
                )
                entity_ids = direct_ids | resolved_ids

                if not entity_ids:
                    return EpisodeSearchResult(
                        plan=plan,
                        hits=(),
                        mode="exact_entity_no_match",
                    )

                if allowed_episode_ids:
                    allowed_episode_ids &= entity_ids
                else:
                    allowed_episode_ids = set(entity_ids)

            if not allowed_episode_ids:
                return EpisodeSearchResult(
                    plan=plan,
                    hits=(),
                    mode="exact_entity_no_match",
                )

        rows = self._database.search_episodes(
            start_day=plan.temporal.start_day,
            end_day=plan.temporal.end_day,
            app=plan.app,
            content_type=plan.content_type,
            limit=max(int(limit), 1) * 5,
        )

        hits: list[EpisodeHit] = []

        for row in rows:
            episode_id = str(row["id"])
            if (
                allowed_episode_ids is not None
                and episode_id not in allowed_episode_ids
            ):
                continue

            title = self._decrypt_optional(
                row.get("title_blob")
            )
            summary = self._decrypt_optional(
                row.get("summary_blob")
            )
            member_count = self._database.query(
                """
                SELECT COUNT(*) AS n
                FROM episode_memories
                WHERE episode_id = ?
                """,
                (episode_id,),
            )[0]["n"]

            hits.append(
                EpisodeHit(
                    episode_id=episode_id,
                    started_ts=float(row["started_ts"]),
                    ended_ts=float(row["ended_ts"]),
                    day=str(row["day"]),
                    app=str(row.get("app") or ""),
                    content_type=str(
                        row.get("content_type") or "other"
                    ),
                    title=title,
                    summary=summary,
                    confidence=float(
                        row.get("confidence") or 0.0
                    ),
                    memory_count=int(member_count),
                )
            )

            if len(hits) >= int(limit):
                break

        mode = (
            "exact_entity_metadata"
            if plan.entities
            else "indexed_metadata"
        )
        return EpisodeSearchResult(
            plan=plan,
            hits=tuple(hits),
            mode=mode,
        )

    def context_for_hits(
        self,
        hits: tuple[EpisodeHit, ...],
        *,
        limit: int = 4,
    ) -> list[dict[str, Any]]:
        """Build model context without IDs, paths, hashes, or storage fields."""
        context: list[dict[str, Any]] = []

        for hit in hits:
            members = self._database.list_episode_memories(
                hit.episode_id
            )

            for member in members:
                if bool(member.get("dropped")) or bool(
                    member.get("sensitive")
                ):
                    continue

                caption = str(
                    member.get("caption") or ""
                )
                if member.get("text_blob"):
                    caption = self._vault.decrypt_text(
                        str(member["text_blob"])
                    )

                title = hit.title
                if member.get("title_blob"):
                    title = self._vault.decrypt_text(
                        str(member["title_blob"])
                    )
                elif member.get("title"):
                    title = str(member["title"])

                context.append(
                    {
                        "ts": float(member["ts"]),
                        "time_human": str(member["day"]),
                        "day": str(member["day"]),
                        "app": str(
                            member.get("app") or hit.app
                        ),
                        "title": title,
                        "caption": caption,
                        "content_type": hit.content_type,
                        "episode_summary": hit.summary,
                    }
                )

                if len(context) >= max(int(limit), 1):
                    return context

        return context

    def _decrypt_optional(self, value: Any) -> str:
        if not value:
            return ""
        return self._vault.decrypt_text(str(value))


episode_retriever = EpisodeRetriever()
