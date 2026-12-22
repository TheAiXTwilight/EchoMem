from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from backend.retrieval.episode_retriever import EpisodeHit
from backend.retrieval.semantic_episode import SemanticEpisodeRanker
from backend.storage.db import Database


class FakeEmbedder:
    async def embed_one(self, text: str):
        return [0.1, 0.2, 0.3], "fake"


class FakeVectors:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.calls = 0

    def search(self, vector, limit: int):
        self.calls += 1
        return list(self.rows)[:limit]


def _hit(episode_id: str, day: str) -> EpisodeHit:
    return EpisodeHit(
        episode_id=episode_id,
        started_ts=1000.0,
        ended_ts=1010.0,
        day=day,
        app="Safari",
        content_type="browsing",
        title="Article",
        summary="Browsing activity.",
        confidence=0.9,
        memory_count=1,
    )


def _memory(memory_id: str, day: str) -> dict:
    return {
        "id": memory_id,
        "ts": 1000.0,
        "day": day,
        "app": "Safari",
        "title": "",
        "title_blob": None,
        "caption": "",
        "text_blob": None,
        "phash": memory_id,
        "frame_path": "",
        "encrypted": 0,
        "sensitive": 0,
        "dropped": 0,
        "drop_reason": None,
        "engine": "test",
        "model": "",
        "duration_ms": 1,
    }


def _attach(
    database: Database,
    episode_id: str,
    memory_id: str,
    day: str,
) -> None:
    database.upsert_memory(
        _memory(memory_id, day)
    )
    database.persist_episode(
        {
            "id": episode_id,
            "started_ts": 1000.0,
            "ended_ts": 1010.0,
            "day": day,
            "app": "Safari",
            "content_type": "browsing",
            "title_blob": "encrypted",
            "summary_blob": "encrypted",
            "confidence": 0.9,
            "created_at": 1000.0,
            "updated_at": 1010.0,
        },
        [(memory_id, 0, 1000.0)],
    )


def test_semantic_order_is_limited_to_exact_candidates(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "test.db")

    _attach(database, "e1", "m1", "2026-01-01")
    _attach(database, "e2", "m2", "2026-01-01")
    _attach(database, "outside", "m3", "2026-02-01")

    vectors = FakeVectors(
        [
            {"id": "m3", "_distance": 0.01},
            {"id": "m2", "_distance": 0.02},
            {"id": "m1", "_distance": 0.03},
        ]
    )
    ranker = SemanticEpisodeRanker(
        database=database,
        vectors=vectors,
        embedder=FakeEmbedder(),
    )

    ranked = asyncio.run(
        ranker.rank(
            "dependency resolution",
            (_hit("e1", "2026-01-01"), _hit("e2", "2026-01-01")),
            limit=2,
        )
    )

    assert [hit.episode_id for hit in ranked] == [
        "e2",
        "e1",
    ]
    assert all(
        hit.episode_id != "outside"
        for hit in ranked
    )


def test_no_semantic_intersection_returns_no_evidence(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "test.db")
    _attach(database, "e1", "m1", "2026-01-01")
    _attach(database, "outside", "m2", "2026-02-01")

    ranker = SemanticEpisodeRanker(
        database=database,
        vectors=FakeVectors(
            [{"id": "m2", "_distance": 0.01}]
        ),
        embedder=FakeEmbedder(),
    )

    ranked = asyncio.run(
        ranker.rank(
            "unmatched topic",
            (_hit("e1", "2026-01-01"),),
        )
    )

    assert ranked == ()


def test_empty_candidates_do_not_embed_or_search(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "test.db")
    vectors = FakeVectors([])
    embedder = FakeEmbedder()

    ranker = SemanticEpisodeRanker(
        database=database,
        vectors=vectors,
        embedder=embedder,
    )

    ranked = asyncio.run(
        ranker.rank(
            "anything",
            (),
        )
    )

    assert ranked == ()
    assert vectors.calls == 0
