from __future__ import annotations

from pathlib import Path

import pytest

from backend.services.episode_service import EpisodeService
from backend.storage.crypto import Vault, VaultLockedError
from backend.storage.db import Database


PASSWORD = "correct horse battery staple"


def _memory(
    memory_id: str,
    ts: float,
    *,
    day: str,
    title_blob: str,
) -> dict:
    return {
        "id": memory_id,
        "ts": ts,
        "day": day,
        "app": "Safari",
        "title": "",
        "title_blob": title_blob,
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


def _components(
    tmp_path: Path,
) -> tuple[Database, Vault, EpisodeService]:
    database = Database(tmp_path / "test.db")
    vault = Vault(
        path=tmp_path / "vault.json",
        iterations=10_000,
    )
    vault.initialise(PASSWORD)
    service = EpisodeService(
        database=database,
        vault=vault,
        max_gap_s=300.0,
    )
    return database, vault, service


def test_runtime_service_rebuilds_only_requested_day(
    tmp_path: Path,
) -> None:
    database, vault, service = _components(tmp_path)

    for memory_id, ts, day in (
        ("m1", 1000.0, "2026-01-01"),
        ("m2", 1010.0, "2026-01-01"),
        ("m3", 2000.0, "2026-01-02"),
    ):
        database.upsert_memory(
            _memory(
                memory_id,
                ts,
                day=day,
                title_blob=vault.encrypt_text("Article"),
            )
        )

    first = service.rebuild_day("2026-01-01")

    assert first == {
        "day": "2026-01-01",
        "episodes": 1,
        "memberships": 2,
        "summary_categories": 1,
    }
    assert len(
        database.list_episodes(day="2026-01-01")
    ) == 1
    assert database.list_episodes(
        day="2026-01-02"
    ) == []

    second = service.rebuild_day("2026-01-02")
    assert second["episodes"] == 1
    assert second["memberships"] == 1


def test_runtime_service_is_idempotent(
    tmp_path: Path,
) -> None:
    database, vault, service = _components(tmp_path)

    database.upsert_memory(
        _memory(
            "m1",
            1000.0,
            day="2026-01-01",
            title_blob=vault.encrypt_text("Article"),
        )
    )

    first = service.rebuild_day("2026-01-01")
    second = service.rebuild_day("2026-01-01")

    assert first == second
    assert len(
        database.list_episodes(day="2026-01-01")
    ) == 1
    assert database.query(
        "SELECT COUNT(*) AS n FROM episode_memories"
    )[0]["n"] == 1


def test_runtime_service_requires_unlocked_vault(
    tmp_path: Path,
) -> None:
    database, vault, service = _components(tmp_path)

    database.upsert_memory(
        _memory(
            "m1",
            1000.0,
            day="2026-01-01",
            title_blob=vault.encrypt_text("Article"),
        )
    )
    vault.lock()

    with pytest.raises(VaultLockedError):
        service.rebuild_day("2026-01-01")

    assert database.list_episodes(
        day="2026-01-01"
    ) == []
