from __future__ import annotations

from pathlib import Path

import pytest

from backend.services.entity_index import EntityIndex
from backend.storage.crypto import Vault, VaultLockedError
from backend.storage.db import Database


PASSWORD = "correct horse battery staple"


def _memory(
    memory_id: str,
    *,
    sensitive: int = 0,
    dropped: int = 0,
) -> dict:
    return {
        "id": memory_id,
        "ts": 1000.0,
        "day": "2026-01-01",
        "app": "Messages",
        "title": "Conversation",
        "caption": "",
        "text_blob": "encrypted-content",
        "phash": "abcd",
        "frame_path": "",
        "encrypted": 1,
        "sensitive": sensitive,
        "dropped": dropped,
        "drop_reason": (
            "privacy-test"
            if sensitive or dropped
            else None
        ),
        "engine": "test",
        "model": "",
        "duration_ms": 1,
    }


def _service(tmp_path: Path) -> tuple[EntityIndex, Database, Vault]:
    database = Database(tmp_path / "test.db")
    vault = Vault(
        path=tmp_path / "vault.json",
        iterations=10_000,
    )
    vault.initialise(PASSWORD)
    return EntityIndex(database=database, vault=vault), database, vault


def test_index_and_find_memory_entity(tmp_path: Path) -> None:
    service, database, _ = _service(tmp_path)
    database.upsert_memory(_memory("memory-1"))

    entity_id = service.index_memory_entity(
        memory_id="memory-1",
        entity_type="person",
        value="Alice Smith",
        confidence=0.95,
        created_at=1000.0,
    )

    assert entity_id > 0

    matches = service.find(
        entity_type="person",
        value="Alice Smith",
    )

    assert len(matches) == 1
    assert matches[0].value == "Alice Smith"
    assert matches[0].entity_type == "person"
    assert matches[0].confidence == 0.95
    assert matches[0].memory_id == "memory-1"
    assert matches[0].created_at == 1000.0
    assert not hasattr(matches[0], "blind_token")


def test_lookup_uses_stable_normalization(tmp_path: Path) -> None:
    service, database, _ = _service(tmp_path)
    database.upsert_memory(_memory("memory-1"))

    service.index_memory_entity(
        memory_id="memory-1",
        entity_type="PERSON",
        value="  Alice   Smith ",
        confidence=0.9,
    )

    matches = service.find(
        entity_type="person",
        value="ALICE SMITH",
    )

    assert len(matches) == 1
    assert matches[0].value == "  Alice   Smith "


def test_indexing_is_idempotent(tmp_path: Path) -> None:
    service, database, _ = _service(tmp_path)
    database.upsert_memory(_memory("memory-1"))

    first = service.index_memory_entity(
        memory_id="memory-1",
        entity_type="person",
        value="Alice",
        confidence=0.9,
    )
    second = service.index_memory_entity(
        memory_id="memory-1",
        entity_type="person",
        value="Alice",
        confidence=0.9,
    )

    assert first == second
    assert len(
        service.find(
            entity_type="person",
            value="Alice",
        )
    ) == 1


def test_dropped_memory_cannot_be_indexed(tmp_path: Path) -> None:
    service, database, _ = _service(tmp_path)
    database.upsert_memory(
        _memory(
            "memory-dropped",
            sensitive=1,
            dropped=1,
        )
    )

    with pytest.raises(ValueError, match="privacy-approved"):
        service.index_memory_entity(
            memory_id="memory-dropped",
            entity_type="person",
            value="Alice",
            confidence=0.9,
        )

    assert database.query(
        "SELECT COUNT(*) AS n FROM memory_entities"
    )[0]["n"] == 0


def test_sensitive_memory_cannot_be_indexed(tmp_path: Path) -> None:
    service, database, _ = _service(tmp_path)
    database.upsert_memory(
        _memory(
            "memory-sensitive",
            sensitive=1,
            dropped=0,
        )
    )

    with pytest.raises(ValueError, match="privacy-approved"):
        service.index_memory_entity(
            memory_id="memory-sensitive",
            entity_type="person",
            value="Alice",
            confidence=0.9,
        )


def test_missing_memory_cannot_be_indexed(tmp_path: Path) -> None:
    service, _, _ = _service(tmp_path)

    with pytest.raises(ValueError, match="does not exist"):
        service.index_memory_entity(
            memory_id="missing",
            entity_type="person",
            value="Alice",
            confidence=0.9,
        )


def test_locked_vault_blocks_index_and_lookup(tmp_path: Path) -> None:
    service, database, vault = _service(tmp_path)
    database.upsert_memory(_memory("memory-1"))
    vault.lock()

    with pytest.raises(VaultLockedError):
        service.index_memory_entity(
            memory_id="memory-1",
            entity_type="person",
            value="Alice",
            confidence=0.9,
        )

    with pytest.raises(VaultLockedError):
        service.find(
            entity_type="person",
            value="Alice",
        )
