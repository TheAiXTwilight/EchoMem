from __future__ import annotations

from pathlib import Path

from backend.retrieval.episode_retriever import EpisodeRetriever
from backend.services.capture_entities import CaptureEntityIndexer
from backend.services.entity_index import EntityIndex
from backend.storage.crypto import Vault
from backend.storage.db import Database


PASSWORD = "correct horse battery staple"


def _memory(memory_id: str) -> dict:
    return {
        "id": memory_id,
        "ts": 1000.0,
        "day": "2026-01-01",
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
    indexer = CaptureEntityIndexer(
        entities=entities,
    )
    return database, vault, entities, indexer


def test_chat_title_is_indexed_as_conversation(
    tmp_path: Path,
) -> None:
    database, _, entities, indexer = _components(tmp_path)
    database.upsert_memory(_memory("m1"))

    result = indexer.index_approved_memory(
        memory_id="m1",
        app="Messages",
        title="Alice",
        created_at=1000.0,
    )

    assert result.indexed is True
    assert result.entity_type == "conversation"

    matches = entities.find(
        entity_type="conversation",
        value="Alice",
    )
    assert len(matches) == 1
    assert matches[0].value == "Alice"


def test_non_chat_title_is_not_indexed(tmp_path: Path) -> None:
    database, _, _, indexer = _components(tmp_path)
    database.upsert_memory(_memory("m1"))

    result = indexer.index_approved_memory(
        memory_id="m1",
        app="Safari",
        title="Alice",
        created_at=1000.0,
    )

    assert result.indexed is False
    assert database.query(
        "SELECT COUNT(*) AS n FROM memory_entities"
    )[0]["n"] == 0


def test_generic_or_long_chat_titles_are_rejected(
    tmp_path: Path,
) -> None:
    database, _, _, indexer = _components(tmp_path)
    database.upsert_memory(_memory("m1"))

    generic = indexer.index_approved_memory(
        memory_id="m1",
        app="Messages",
        title="New Message",
        created_at=1000.0,
    )
    long_value = indexer.index_approved_memory(
        memory_id="m1",
        app="Messages",
        title="one two three four five six seven eight nine",
        created_at=1000.0,
    )

    assert generic.indexed is False
    assert long_value.indexed is False


def test_person_language_finds_conversation_entity(
    tmp_path: Path,
) -> None:
    database, vault, entities, indexer = _components(tmp_path)
    database.upsert_memory(_memory("m1"))

    database.persist_episode(
        {
            "id": "e1",
            "started_ts": 1000.0,
            "ended_ts": 1010.0,
            "day": "2026-01-01",
            "app": "Messages",
            "content_type": "chat",
            "title_blob": vault.encrypt_text("Alice"),
            "summary_blob": vault.encrypt_text(
                "One retained conversation."
            ),
            "confidence": 0.9,
            "created_at": 1000.0,
            "updated_at": 1010.0,
        },
        [("m1", 0, 1000.0)],
    )

    indexer.index_approved_memory(
        memory_id="m1",
        app="Messages",
        title="Alice",
        created_at=1000.0,
    )

    retriever = EpisodeRetriever(
        database=database,
        vault=vault,
        entities=entities,
    )
    result = retriever.search(
        "When did I talk with Alice?"
    )

    assert result.mode == "exact_entity_metadata"
    assert len(result.hits) == 1
    assert result.hits[0].title == "Alice"
