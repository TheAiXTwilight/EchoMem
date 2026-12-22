from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from backend.retrieval.episode_retriever import EpisodeRetriever
from backend.services.entity_index import EntityIndex
from backend.storage.crypto import Vault
from backend.storage.db import Database


NOW = datetime(
    2026,
    12,
    16,
    15,
    30,
    tzinfo=ZoneInfo("Asia/Kolkata"),
)
PASSWORD = "correct horse battery staple"


def _memory(memory_id: str, ts: float, day: str) -> dict:
    return {
        "id": memory_id,
        "ts": ts,
        "day": day,
        "app": "Messages",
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


def _components(tmp_path: Path):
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
    return database, vault, entities, retriever


def _episode(
    database: Database,
    vault: Vault,
    *,
    episode_id: str,
    memory_id: str,
    day: str,
    ts: float,
    app: str = "Messages",
    content_type: str = "chat",
) -> None:
    database.upsert_memory(
        _memory(memory_id, ts, day)
    )
    database.persist_episode(
        {
            "id": episode_id,
            "started_ts": ts,
            "ended_ts": ts + 10,
            "day": day,
            "app": app,
            "content_type": content_type,
            "title_blob": vault.encrypt_text("Conversation"),
            "summary_blob": vault.encrypt_text(
                "One retained conversation."
            ),
            "confidence": 0.9,
            "created_at": ts,
            "updated_at": ts + 10,
        },
        [(memory_id, 0, ts)],
    )


def test_temporal_metadata_search(tmp_path: Path) -> None:
    database, vault, _, retriever = _components(tmp_path)

    _episode(
        database,
        vault,
        episode_id="e1",
        memory_id="m1",
        day="2026-12-13",
        ts=1000.0,
        app="Safari",
        content_type="browsing",
    )
    _episode(
        database,
        vault,
        episode_id="e2",
        memory_id="m2",
        day="2026-12-12",
        ts=900.0,
        app="Safari",
        content_type="browsing",
    )

    result = retriever.search(
        "What was I browsing three days ago?",
        now=NOW,
    )

    assert result.mode == "indexed_metadata"
    assert len(result.hits) == 1
    assert result.hits[0].day == "2026-12-13"
    assert result.hits[0].title == "Conversation"


def test_application_and_content_type_filters(tmp_path: Path) -> None:
    database, vault, _, retriever = _components(tmp_path)

    _episode(
        database,
        vault,
        episode_id="e1",
        memory_id="m1",
        day="2026-12-16",
        ts=1000.0,
        app="Terminal",
        content_type="terminal",
    )
    _episode(
        database,
        vault,
        episode_id="e2",
        memory_id="m2",
        day="2026-12-16",
        ts=1010.0,
        app="Safari",
        content_type="browsing",
    )

    result = retriever.search(
        "What command did I run in Terminal today?",
        now=NOW,
    )

    assert len(result.hits) == 1
    assert result.hits[0].app == "Terminal"
    assert result.hits[0].content_type == "terminal"


def test_exact_entity_match_resolves_memory_membership(
    tmp_path: Path,
) -> None:
    database, vault, entities, retriever = _components(tmp_path)

    _episode(
        database,
        vault,
        episode_id="e1",
        memory_id="m1",
        day="2026-12-11",
        ts=1000.0,
    )
    _episode(
        database,
        vault,
        episode_id="e2",
        memory_id="m2",
        day="2026-12-11",
        ts=1100.0,
    )

    entities.index_memory_entity(
        memory_id="m1",
        entity_type="person",
        value="Alice",
        confidence=0.95,
    )

    result = retriever.search(
        "What did Alice and I discuss five days ago?",
        now=NOW,
    )

    assert result.mode == "exact_entity_metadata"
    assert len(result.hits) == 1
    assert result.hits[0].episode_id == "e1"


def test_named_entity_without_index_match_returns_no_results(
    tmp_path: Path,
) -> None:
    database, vault, _, retriever = _components(tmp_path)

    _episode(
        database,
        vault,
        episode_id="e1",
        memory_id="m1",
        day="2026-12-11",
        ts=1000.0,
    )

    result = retriever.search(
        "When did I talk with Alice?",
        now=NOW,
    )

    assert result.mode == "exact_entity_no_match"
    assert result.hits == ()
