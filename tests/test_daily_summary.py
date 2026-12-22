from __future__ import annotations

from pathlib import Path

import pytest

from backend.services.daily_summary import DailySummaryService
from backend.storage.crypto import Vault, VaultLockedError
from backend.storage.db import Database


PASSWORD = "correct horse battery staple"


def _components(tmp_path: Path):
    database = Database(tmp_path / "test.db")
    vault = Vault(
        path=tmp_path / "vault.json",
        iterations=10_000,
    )
    vault.initialise(PASSWORD)
    service = DailySummaryService(
        database=database,
        vault=vault,
    )
    return database, vault, service


def _memory(
    database: Database,
    memory_id: str,
    day: str,
    ts: float,
) -> None:
    database.upsert_memory(
        {
            "id": memory_id,
            "ts": ts,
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
    )


def _episode(
    database: Database,
    vault: Vault,
    *,
    episode_id: str,
    memory_id: str,
    day: str,
    category: str,
    ts: float,
) -> None:
    _memory(database, memory_id, day, ts)
    database.persist_episode(
        {
            "id": episode_id,
            "started_ts": ts,
            "ended_ts": ts + 10,
            "day": day,
            "app": "Safari",
            "content_type": category,
            "title_blob": vault.encrypt_text("Title"),
            "summary_blob": vault.encrypt_text("Summary"),
            "confidence": 0.9,
            "created_at": ts,
            "updated_at": ts + 10,
        },
        [(memory_id, 0, ts)],
    )


def test_daily_summaries_are_encrypted_and_counted(
    tmp_path: Path,
) -> None:
    database, vault, service = _components(tmp_path)

    _episode(
        database,
        vault,
        episode_id="e1",
        memory_id="m1",
        day="2026-01-01",
        category="browsing",
        ts=1000.0,
    )
    _episode(
        database,
        vault,
        episode_id="e2",
        memory_id="m2",
        day="2026-01-01",
        category="terminal",
        ts=1100.0,
    )

    result = service.rebuild_day("2026-01-01")
    rows = database.list_daily_summaries(
        day="2026-01-01"
    )

    assert result == {
        "day": "2026-01-01",
        "categories": 2,
        "episodes": 2,
        "memories": 2,
    }
    assert len(rows) == 2

    for row in rows:
        decrypted = vault.decrypt_text(
            row["summary_blob"]
        )
        assert "retained" in decrypted
        assert row["summary_blob"] != decrypted


def test_empty_day_removes_stale_summaries(
    tmp_path: Path,
) -> None:
    database, _, service = _components(tmp_path)

    database.upsert_daily_summary(
        day="2026-01-01",
        category="browsing",
        summary_blob="legacy",
        episode_count=1,
        memory_count=1,
        created_at=1000.0,
        updated_at=1000.0,
    )

    result = service.rebuild_day("2026-01-01")

    assert result["categories"] == 0
    assert database.list_daily_summaries(
        day="2026-01-01"
    ) == []


def test_locked_vault_preserves_existing_summaries(
    tmp_path: Path,
) -> None:
    database, vault, service = _components(tmp_path)

    _episode(
        database,
        vault,
        episode_id="e1",
        memory_id="m1",
        day="2026-01-01",
        category="browsing",
        ts=1000.0,
    )
    database.upsert_daily_summary(
        day="2026-01-01",
        category="legacy",
        summary_blob="existing-encrypted-value",
        episode_count=1,
        memory_count=1,
        created_at=1000.0,
        updated_at=1000.0,
    )
    vault.lock()

    with pytest.raises(VaultLockedError):
        service.rebuild_day("2026-01-01")

    rows = database.list_daily_summaries(
        day="2026-01-01"
    )
    assert len(rows) == 1
    assert rows[0]["category"] == "legacy"


def test_rebuild_is_idempotent(tmp_path: Path) -> None:
    database, vault, service = _components(tmp_path)

    _episode(
        database,
        vault,
        episode_id="e1",
        memory_id="m1",
        day="2026-01-01",
        category="browsing",
        ts=1000.0,
    )

    first = service.rebuild_day("2026-01-01")
    second = service.rebuild_day("2026-01-01")

    assert first == second
    assert len(
        database.list_daily_summaries(
            day="2026-01-01"
        )
    ) == 1
