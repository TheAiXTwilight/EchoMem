from __future__ import annotations

from pathlib import Path

import pytest

from backend.services.title_security import TitleSecurity
from backend.storage.crypto import Vault, VaultLockedError
from backend.storage.db import Database


PASSWORD = "correct horse battery staple"


def _memory(
    memory_id: str,
    *,
    title: str,
    sensitive: int = 0,
    dropped: int = 0,
) -> dict:
    return {
        "id": memory_id,
        "ts": 1000.0,
        "day": "2026-01-01",
        "app": "Safari",
        "title": title,
        "title_blob": None,
        "caption": "",
        "text_blob": None,
        "phash": memory_id,
        "frame_path": "",
        "encrypted": 0,
        "sensitive": sensitive,
        "dropped": dropped,
        "drop_reason": "test" if sensitive or dropped else None,
        "engine": "test",
        "model": "",
        "duration_ms": 1,
    }


def _components(
    tmp_path: Path,
) -> tuple[Database, Vault, TitleSecurity]:
    database = Database(tmp_path / "test.db")
    vault = Vault(
        path=tmp_path / "vault.json",
        iterations=10_000,
    )
    vault.initialise(PASSWORD)
    service = TitleSecurity(
        database=database,
        vault=vault,
    )
    return database, vault, service


def test_migration_adds_title_blob(tmp_path: Path) -> None:
    database = Database(tmp_path / "test.db")

    columns = {
        row["name"]
        for row in database.query(
            "PRAGMA table_info(memories)"
        )
    }
    versions = {
        row["version"]
        for row in database.query(
            "SELECT version FROM schema_migrations"
        )
    }

    assert "title_blob" in columns
    assert versions == {1, 2, 3, 4}


def test_retained_title_is_encrypted_and_plaintext_cleared(
    tmp_path: Path,
) -> None:
    database, vault, service = _components(tmp_path)
    database.upsert_memory(
        _memory(
            "safe",
            title="Private article",
        )
    )

    result = service.protect_pending()
    row = database.get_memory("safe")

    assert result == {"encrypted": 1, "cleared": 0}
    assert row is not None
    assert row["title"] == ""
    assert "Private article" not in row["title_blob"]
    assert vault.decrypt_text(row["title_blob"]) == "Private article"


def test_dropped_title_is_removed_not_encrypted(
    tmp_path: Path,
) -> None:
    database, _, service = _components(tmp_path)
    database.upsert_memory(
        _memory(
            "dropped",
            title="Authentication screen",
            sensitive=1,
            dropped=1,
        )
    )

    result = service.protect_pending()
    row = database.get_memory("dropped")

    assert result == {"encrypted": 0, "cleared": 1}
    assert row is not None
    assert row["title"] == ""
    assert row["title_blob"] is None


def test_backfill_is_idempotent(tmp_path: Path) -> None:
    database, _, service = _components(tmp_path)
    database.upsert_memory(
        _memory(
            "safe",
            title="Private article",
        )
    )

    first = service.protect_pending()
    second = service.protect_pending()

    assert first == {"encrypted": 1, "cleared": 0}
    assert second == {"encrypted": 0, "cleared": 0}


def test_locked_vault_preserves_retained_plaintext_for_retry(
    tmp_path: Path,
) -> None:
    database, vault, service = _components(tmp_path)
    database.upsert_memory(
        _memory(
            "safe",
            title="Private article",
        )
    )
    vault.lock()

    with pytest.raises(VaultLockedError):
        service.protect_pending()

    row = database.get_memory("safe")
    assert row is not None
    assert row["title"] == "Private article"
    assert row["title_blob"] is None


def test_legacy_frame_event_details_are_sanitized(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "test.db")

    database.log_event(
        "frame_stored",
        "Safari — Private article title",
    )
    database.log_event(
        "frame_dropped",
        "deterministic privacy rule",
    )

    changed = database.sanitize_legacy_event_details()
    rows = database.query(
        """
        SELECT kind, detail
        FROM events
        ORDER BY id
        """
    )

    assert changed == 1
    assert rows == [
        {
            "kind": "frame_stored",
            "detail": "memory stored",
        },
        {
            "kind": "frame_dropped",
            "detail": "deterministic privacy rule",
        },
    ]

    assert database.sanitize_legacy_event_details() == 0
