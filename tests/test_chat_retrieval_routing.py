from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import backend.api.routes_chat as routes_chat


class FakeEpisodes:
    def __init__(self, *, hits: tuple[Any, ...]) -> None:
        self.result = SimpleNamespace(
            hits=hits,
            mode="indexed_metadata",
            plan=SimpleNamespace(),
        )

    def search(self, question: str, limit: int):
        return self.result

    def context_for_hits(self, hits, limit: int):
        return [
            {
                "app": "Safari",
                "title": "Article",
                "caption": "Safe evidence",
            }
        ]


class FailingLegacyRetriever:
    async def search(self, *args, **kwargs):
        raise AssertionError(
            "legacy vector retrieval should not run"
        )


class FakeLegacyRetriever:
    def __init__(self) -> None:
        self.called = False

    async def search(self, *args, **kwargs):
        self.called = True
        return {
            "hits": [
                {
                    "id": "internal",
                    "app": "Terminal",
                    "caption": "Safe evidence",
                }
            ],
            "mode": "semantic",
        }


def test_exact_episode_answer_skips_vector_search(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        routes_chat,
        "episode_retriever",
        FakeEpisodes(hits=(object(),)),
    )
    monkeypatch.setattr(
        routes_chat,
        "retriever",
        FailingLegacyRetriever(),
    )
    monkeypatch.setattr(
        routes_chat,
        "deterministic_episode_answer",
        lambda question, result: (
            "Grounded exact answer.",
            {"engine": "episode-metadata"},
        ),
    )

    result, hits, deterministic = asyncio.run(
        routes_chat._retrieve_evidence(
            "What was I browsing yesterday?",
            4,
        )
    )

    assert result["mode"] == "indexed_metadata"
    assert len(hits) == 1
    assert deterministic is not None


def test_unconstrained_no_episode_match_uses_vectors(
    monkeypatch,
) -> None:
    legacy = FakeLegacyRetriever()

    monkeypatch.setattr(
        routes_chat,
        "episode_retriever",
        FakeEpisodes(hits=()),
    )
    monkeypatch.setattr(
        routes_chat,
        "retriever",
        legacy,
    )
    monkeypatch.setattr(
        routes_chat,
        "deterministic_episode_answer",
        lambda question, result: None,
    )

    result, hits, deterministic = asyncio.run(
        routes_chat._retrieve_evidence(
            "What was I doing with dependency resolution?",
            4,
        )
    )

    assert legacy.called is True
    assert result["mode"] == "semantic"
    assert len(hits) == 1
    assert deterministic is None


def test_exact_retrieval_reports_stage_timings(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        routes_chat,
        "episode_retriever",
        FakeEpisodes(hits=(object(),)),
    )
    monkeypatch.setattr(
        routes_chat,
        "retriever",
        FailingLegacyRetriever(),
    )
    monkeypatch.setattr(
        routes_chat,
        "deterministic_episode_answer",
        lambda question, result: (
            "Grounded exact answer.",
            {"engine": "episode-metadata"},
        ),
    )

    result, _, _ = asyncio.run(
        routes_chat._retrieve_evidence(
            "What was I browsing yesterday?",
            4,
        )
    )

    stages = result["latency_stages_ms"]
    assert set(stages) == {
        "summary_retrieval",
        "exact_retrieval",
        "semantic_ranking",
        "context_hydration",
        "vector_fallback",
    }
    assert all(
        isinstance(value, int) and value >= 0
        for value in stages.values()
    )
    assert stages["vector_fallback"] == 0


def test_vector_fallback_reports_stage_timings(
    monkeypatch,
) -> None:
    legacy = FakeLegacyRetriever()

    monkeypatch.setattr(
        routes_chat,
        "episode_retriever",
        FakeEpisodes(hits=()),
    )
    monkeypatch.setattr(
        routes_chat,
        "retriever",
        legacy,
    )
    monkeypatch.setattr(
        routes_chat,
        "deterministic_episode_answer",
        lambda question, result: None,
    )

    result, _, _ = asyncio.run(
        routes_chat._retrieve_evidence(
            "What was I doing with dependency resolution?",
            4,
        )
    )

    stages = result["latency_stages_ms"]
    assert legacy.called is True
    assert stages["exact_retrieval"] >= 0
    assert stages["semantic_ranking"] == 0
    assert stages["context_hydration"] == 0
    assert stages["vector_fallback"] >= 0


class FakeSemanticRanker:
    def __init__(self) -> None:
        self.called = False
        self.candidates = None

    async def rank(
        self,
        question,
        candidates,
        *,
        limit,
    ):
        self.called = True
        self.candidates = candidates
        return candidates[:limit]


def test_content_question_semantically_ranks_exact_candidates(
    monkeypatch,
) -> None:
    candidates = (object(), object())
    episodes = FakeEpisodes(hits=candidates)
    ranker = FakeSemanticRanker()

    monkeypatch.setattr(
        routes_chat,
        "episode_retriever",
        episodes,
    )
    monkeypatch.setattr(
        routes_chat,
        "semantic_episode_ranker",
        ranker,
    )
    monkeypatch.setattr(
        routes_chat,
        "retriever",
        FailingLegacyRetriever(),
    )
    monkeypatch.setattr(
        routes_chat,
        "deterministic_episode_answer",
        lambda question, result: None,
    )

    result, hits, deterministic = asyncio.run(
        routes_chat._retrieve_evidence(
            "What did I read about dependency resolution yesterday?",
            4,
        )
    )

    assert ranker.called is True
    assert ranker.candidates == candidates
    assert result["mode"] == (
        "semantic_within_exact_filters"
    )
    assert len(hits) == 1
    assert deterministic is None
    assert (
        result["latency_stages_ms"][
            "vector_fallback"
        ]
        == 0
    )


class FakeSummaryRetriever:
    def __init__(self, *, applicable: bool) -> None:
        self.result = SimpleNamespace(
            applicable=applicable,
            hits=(
                SimpleNamespace(
                    day="2026-12-01",
                    category="browsing",
                    summary="Encrypted summary was decrypted.",
                    episode_count=2,
                    memory_count=3,
                ),
            ) if applicable else (),
            plan=SimpleNamespace(),
        )

    def search(self, question):
        return self.result

    def context_for_hits(self, hits):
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


def test_daily_summary_overview_skips_episode_and_vector_search(
    monkeypatch,
) -> None:
    summaries = FakeSummaryRetriever(
        applicable=True
    )

    monkeypatch.setattr(
        routes_chat,
        "daily_summary_retriever",
        summaries,
    )
    monkeypatch.setattr(
        routes_chat,
        "deterministic_summary_answer",
        lambda result: (
            "Grounded daily overview.",
            {"engine": "daily-summary"},
        ),
    )
    monkeypatch.setattr(
        routes_chat,
        "episode_retriever",
        object(),
    )
    monkeypatch.setattr(
        routes_chat,
        "retriever",
        FailingLegacyRetriever(),
    )

    result, hits, deterministic = asyncio.run(
        routes_chat._retrieve_evidence(
            "Summarize what I did this month",
            4,
        )
    )

    assert result["mode"] == "daily_summary"
    assert len(hits) == 1
    assert deterministic is not None
    assert (
        result["latency_stages_ms"][
            "exact_retrieval"
        ]
        == 0
    )
    assert (
        result["latency_stages_ms"][
            "vector_fallback"
        ]
        == 0
    )
