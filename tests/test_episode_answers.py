from __future__ import annotations

from pathlib import Path

from backend.retrieval.episode_answers import (
    deterministic_episode_answer,
)
from backend.retrieval.episode_retriever import EpisodeRetriever
from backend.services.entity_index import EntityIndex
from backend.storage.crypto import Vault
from backend.storage.db import Database


PASSWORD = "correct horse battery staple"


def _setup(tmp_path: Path):
    database = Database(tmp_path / "test.db")
    vault = Vault(
        path=tmp_path / "vault.json",
        iterations=10_000,
    )
    vault.initialise(PASSWORD)
    entities = EntityIndex(
        database=database,
        vault=vault,
    )
    retriever = EpisodeRetriever(
        database=database,
        vault=vault,
        entities=entities,
    )
    return database, vault, retriever


def _add(
    database: Database,
    vault: Vault,
    *,
    memory_id: str = "m1",
    episode_id: str = "e1",
    day: str = "2026-12-13",
    app: str = "Safari",
    content_type: str = "browsing",
) -> None:
    database.upsert_memory(
        {
            "id": memory_id,
            "ts": 1000.0,
            "day": day,
            "app": app,
            "title": "",
            "title_blob": vault.encrypt_text("Article"),
            "caption": "",
            "text_blob": vault.encrypt_text(
                "Safe retained article content."
            ),
            "phash": memory_id,
            "frame_path": "/internal/path",
            "encrypted": 1,
            "sensitive": 0,
            "dropped": 0,
            "drop_reason": None,
            "engine": "test",
            "model": "",
            "duration_ms": 1,
        }
    )
    database.persist_episode(
        {
            "id": episode_id,
            "started_ts": 1000.0,
            "ended_ts": 1010.0,
            "day": day,
            "app": app,
            "content_type": content_type,
            "title_blob": vault.encrypt_text("Article"),
            "summary_blob": vault.encrypt_text(
                "One browsing capture."
            ),
            "confidence": 0.9,
            "created_at": 1000.0,
            "updated_at": 1010.0,
        },
        [(memory_id, 0, 1000.0)],
    )


def test_safe_context_excludes_internal_fields(
    tmp_path: Path,
) -> None:
    database, vault, retriever = _setup(tmp_path)
    _add(database, vault)

    result = retriever.search(
        "What was I browsing on 2026-12-13?"
    )
    context = retriever.context_for_hits(
        result.hits
    )

    assert len(context) == 1
    assert context[0]["caption"] == (
        "Safe retained article content."
    )
    assert set(context[0]) == {
        "ts",
        "time_human",
        "day",
        "app",
        "title",
        "caption",
        "content_type",
        "episode_summary",
    }
    assert "id" not in context[0]
    assert "path" not in context[0]
    assert "/internal/path" not in str(context)


def test_when_question_is_answered_deterministically(
    tmp_path: Path,
) -> None:
    database, vault, retriever = _setup(tmp_path)
    _add(
        database,
        vault,
        app="Messages",
        content_type="chat",
    )

    result = retriever.search(
        "When did I use Messages on 2026-12-13?"
    )
    answer = deterministic_episode_answer(
        "When did I use Messages on 2026-12-13?",
        result,
    )

    assert answer is not None
    text, meta = answer
    assert text == (
        "I found retained conversation activity "
        "on 13 Dec 2026 in Messages."
    )
    assert "id" not in meta
    assert "path" not in meta


def test_exact_no_entity_match_returns_grounded_refusal(
    tmp_path: Path,
) -> None:
    _, _, retriever = _setup(tmp_path)

    result = retriever.search(
        "When did I talk with Alice?"
    )
    answer = deterministic_episode_answer(
        "When did I talk with Alice?",
        result,
    )

    assert answer is not None
    assert "could not find" in answer[0].lower()


def test_discussion_question_requires_grounded_synthesis(
    tmp_path: Path,
) -> None:
    database, vault, retriever = _setup(tmp_path)
    _add(
        database,
        vault,
        app="Messages",
        content_type="chat",
    )

    result = retriever.search(
        "What did I discuss in Messages on 2026-12-13?"
    )

    assert deterministic_episode_answer(
        "What did I discuss in Messages on 2026-12-13?",
        result,
    ) is None
