"""Semantic ranking constrained to deterministic episode candidates."""

from __future__ import annotations

from typing import Any, Protocol, Sequence

from .episode_retriever import EpisodeHit
from ..models.registry import registry
from ..storage.db import Database, db
from ..storage.vector import VectorStore, store


class Embedder(Protocol):
    async def embed_one(
        self,
        text: str,
    ) -> tuple[Sequence[float], str]:
        ...


class RegistryEmbedder:
    async def embed_one(
        self,
        text: str,
    ) -> tuple[Sequence[float], str]:
        return await registry.embed_one(text)


class SemanticEpisodeRanker:
    def __init__(
        self,
        *,
        database: Database = db,
        vectors: VectorStore = store,
        embedder: Embedder | None = None,
    ) -> None:
        self._database = database
        self._vectors = vectors
        self._embedder = embedder or RegistryEmbedder()

    async def rank(
        self,
        query: str,
        candidates: tuple[EpisodeHit, ...],
        *,
        limit: int = 4,
    ) -> tuple[EpisodeHit, ...]:
        """Rank only candidate episodes; never widen exact filters."""
        if not candidates:
            return ()

        vector, _ = await self._embedder.embed_one(query)
        search_limit = min(
            max(int(limit) * 20, 50),
            500,
        )
        rows = self._vectors.search(
            vector,
            limit=search_limit,
        )

        memory_ids = [
            str(row.get("id") or "")
            for row in rows
            if row.get("id")
        ]
        membership = (
            self._database.map_memories_to_episodes(
                memory_ids
            )
        )
        candidate_by_id = {
            hit.episode_id: hit
            for hit in candidates
        }

        ranked: list[EpisodeHit] = []
        seen: set[str] = set()

        for row in rows:
            memory_id = str(row.get("id") or "")
            for episode_id in membership.get(
                memory_id,
                set(),
            ):
                if (
                    episode_id in candidate_by_id
                    and episode_id not in seen
                ):
                    ranked.append(
                        candidate_by_id[episode_id]
                    )
                    seen.add(episode_id)

                    if len(ranked) >= max(int(limit), 1):
                        return tuple(ranked)

        return tuple(ranked)


semantic_episode_ranker = SemanticEpisodeRanker()
