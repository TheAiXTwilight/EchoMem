from __future__ import annotations

from pathlib import Path

import pytest

from backend.services.episode_builder import EpisodeCoordinator
from backend.storage.crypto import Vault, VaultLockedError
from backend.storage.db import Database


PASSWORD = "correct horse battery staple"


def _memory(
    memory_id: str,
    ts: float,
    *,
    day: str,
    app: str,
    title_blob: str | None,
    sensitive: int = 0,
    dropped: int = 0,
) -> dict:
    return {
        "id": memory_id,
        "ts": ts,
        "day": day,
        "app": app,
        "title": "",
        "title_blob": title_blob,
        "caption": "",
        "text_blob": None,
        "phash": memory_id,
        "frame_path": "",
        "encrypted": 0,
        "sensitive": sensitive,
        "dropped": dropped,
        "drop_reason": None,
        "engine": "test",
        "model": "",
        "duration_ms": 1,
    }


def _components(
    tmp_path: Path,
) -> tuple[Database, Vault, EpisodeCoordinator]:
    database = Database(tmp_path / "test.db")
    vault = Vault(
        path=tmp_path / "vault.json",
        iterations=10_000,
    )
    vault.initialise(PASSWORD)
    coordinator = EpisodeCoordinator(
        database=database,
        vault=vault,
        max_gap_s=300.0,
    )
    return database, vault, coordinator


def test_coordinator_decrypts_titles_for_planning(
    tmp_path: Path,
) -> None:
    database, vault, coordinator = _components(tmp_path)

    database.upsert_memory(
        _memory(
            "m1",
            1000.0,
            day="2026-01-01",
            app="Messages",
            title_blob=vault.encrypt_text("Alice"),
        )
    )
    database.upsert_memory(
        _memory(
            "m2",
            1010.0,
            day="2026-01-01",
            app="Messages",
            title_blob=vault.encrypt_text("Alice"),
        )
    )

    episodes = coordinator.plan_day("2026-01-01")

    assert len(episodes) == 1
    assert episodes[0].title == "Alice"
    assert episodes[0].content_type == "chat"
    assert episodes[0].memory_ids == ("m1", "m2")


def test_coordinator_keeps_days_separate(
    tmp_path: Path,
) -> None:
    database, vault, coordinator = _components(tmp_path)

    for memory_id, ts, day in (
        ("m1", 1000.0, "2026-01-01"),
        ("m2", 1010.0, "2026-01-02"),
    ):
        database.upsert_memory(
            _memory(
                memory_id,
                ts,
                day=day,
                app="Safari",
                title_blob=vault.encrypt_text("Article"),
            )
        )

    first = coordinator.plan_day("2026-01-01")
    all_episodes = coordinator.plan_all()

    assert len(first) == 1
    assert first[0].memory_ids == ("m1",)
    assert len(all_episodes) == 2


def test_coordinator_query_excludes_unsafe_rows(
    tmp_path: Path,
) -> None:
    database, vault, coordinator = _components(tmp_path)

    database.upsert_memory(
        _memory(
            "safe",
            1000.0,
            day="2026-01-01",
            app="Safari",
            title_blob=vault.encrypt_text("Safe"),
        )
    )
    database.upsert_memory(
        _memory(
            "unsafe",
            1010.0,
            day="2026-01-01",
            app="Safari",
            title_blob=None,
            sensitive=1,
            dropped=1,
        )
    )

    episodes = coordinator.plan_day("2026-01-01")

    assert len(episodes) == 1
    assert episodes[0].memory_ids == ("safe",)


def test_locked_vault_blocks_encrypted_planning(
    tmp_path: Path,
) -> None:
    database, vault, coordinator = _components(tmp_path)

    database.upsert_memory(
        _memory(
            "m1",
            1000.0,
            day="2026-01-01",
            app="Safari",
            title_blob=vault.encrypt_text("Private article"),
        )
    )
    vault.lock()

    with pytest.raises(VaultLockedError):
        coordinator.plan_day("2026-01-01")

    assert database.query(
        "SELECT COUNT(*) AS n FROM memory_episodes"
    )[0]["n"] == 0


def test_planning_performs_no_episode_writes(
    tmp_path: Path,
) -> None:
    database, vault, coordinator = _components(tmp_path)

    database.upsert_memory(
        _memory(
            "m1",
            1000.0,
            day="2026-01-01",
            app="Terminal",
            title_blob=vault.encrypt_text("project"),
        )
    )

    coordinator.plan_all()

    assert database.query(
        "SELECT COUNT(*) AS n FROM memory_episodes"
    )[0]["n"] == 0
    assert database.query(
        "SELECT COUNT(*) AS n FROM episode_memories"
    )[0]["n"] == 0


def test_rebuild_day_persists_encrypted_episodes(
    tmp_path: Path,
) -> None:
    database, vault, coordinator = _components(tmp_path)

    for memory_id, ts, title in (
        ("m1", 1000.0, "First article"),
        ("m2", 1010.0, "Second article"),
    ):
        database.upsert_memory(
            _memory(
                memory_id,
                ts,
                day="2026-01-01",
                app="Safari",
                title_blob=vault.encrypt_text(title),
            )
        )

    planned = coordinator.rebuild_day("2026-01-01")

    assert len(planned) == 1
    stored = database.list_episodes(
        day="2026-01-01",
    )
    assert len(stored) == 1
    assert stored[0]["title_blob"] != "First article"
    assert (
        vault.decrypt_text(stored[0]["title_blob"])
        == "First article"
    )

    members = database.list_episode_memories(
        stored[0]["id"]
    )
    assert [row["id"] for row in members] == [
        "m1",
        "m2",
    ]


def test_rebuild_replaces_stale_day_without_touching_other_days(
    tmp_path: Path,
) -> None:
    database, vault, coordinator = _components(tmp_path)

    for memory_id, ts, day in (
        ("m1", 1000.0, "2026-01-01"),
        ("m2", 2000.0, "2026-01-02"),
    ):
        database.upsert_memory(
            _memory(
                memory_id,
                ts,
                day=day,
                app="Safari",
                title_blob=vault.encrypt_text("Article"),
            )
        )

    coordinator.rebuild_day("2026-01-01")
    coordinator.rebuild_day("2026-01-02")

    first_before = database.list_episodes(
        day="2026-01-01",
    )
    second_before = database.list_episodes(
        day="2026-01-02",
    )

    coordinator.rebuild_day("2026-01-01")

    first_after = database.list_episodes(
        day="2026-01-01",
    )
    second_after = database.list_episodes(
        day="2026-01-02",
    )

    assert len(first_after) == 1
    assert first_after[0]["id"] == first_before[0]["id"]
    assert second_after == second_before


def test_rebuild_empty_day_removes_only_that_days_episodes(
    tmp_path: Path,
) -> None:
    database, vault, coordinator = _components(tmp_path)

    row = _memory(
        "m1",
        1000.0,
        day="2026-01-01",
        app="Safari",
        title_blob=vault.encrypt_text("Article"),
    )
    database.upsert_memory(row)
    coordinator.rebuild_day("2026-01-01")

    database.delete_memory("m1")
    planned = coordinator.rebuild_day("2026-01-01")

    assert planned == []
    assert database.list_episodes(
        day="2026-01-01",
    ) == []
    assert database.query(
        "SELECT COUNT(*) AS n FROM episode_memories"
    )[0]["n"] == 0


def test_rebuild_day_persists_encrypted_episodes(
    tmp_path: Path,
) -> None:
    database, vault, coordinator = _components(tmp_path)

    for memory_id, ts, title in (
        ("m1", 1000.0, "First article"),
        ("m2", 1010.0, "Second article"),
    ):
        database.upsert_memory(
            _memory(
                memory_id,
                ts,
                day="2026-01-01",
                app="Safari",
                title_blob=vault.encrypt_text(title),
            )
        )

    planned = coordinator.rebuild_day("2026-01-01")

    assert len(planned) == 1
    stored = database.list_episodes(
        day="2026-01-01",
    )
    assert len(stored) == 1
    assert stored[0]["title_blob"] != "First article"
    assert (
        vault.decrypt_text(stored[0]["title_blob"])
        == "First article"
    )

    members = database.list_episode_memories(
        stored[0]["id"]
    )
    assert [row["id"] for row in members] == [
        "m1",
        "m2",
    ]


def test_rebuild_replaces_stale_day_without_touching_other_days(
    tmp_path: Path,
) -> None:
    database, vault, coordinator = _components(tmp_path)

    for memory_id, ts, day in (
        ("m1", 1000.0, "2026-01-01"),
        ("m2", 2000.0, "2026-01-02"),
    ):
        database.upsert_memory(
            _memory(
                memory_id,
                ts,
                day=day,
                app="Safari",
                title_blob=vault.encrypt_text("Article"),
            )
        )

    coordinator.rebuild_day("2026-01-01")
    coordinator.rebuild_day("2026-01-02")

    first_before = database.list_episodes(
        day="2026-01-01",
    )
    second_before = database.list_episodes(
        day="2026-01-02",
    )

    coordinator.rebuild_day("2026-01-01")

    first_after = database.list_episodes(
        day="2026-01-01",
    )
    second_after = database.list_episodes(
        day="2026-01-02",
    )

    assert len(first_after) == 1
    assert first_after[0]["id"] == first_before[0]["id"]
    assert second_after == second_before


def test_rebuild_empty_day_removes_only_that_days_episodes(
    tmp_path: Path,
) -> None:
    database, vault, coordinator = _components(tmp_path)

    row = _memory(
        "m1",
        1000.0,
        day="2026-01-01",
        app="Safari",
        title_blob=vault.encrypt_text("Article"),
    )
    database.upsert_memory(row)
    coordinator.rebuild_day("2026-01-01")

    database.delete_memory("m1")
    planned = coordinator.rebuild_day("2026-01-01")

    assert planned == []
    assert database.list_episodes(
        day="2026-01-01",
    ) == []
    assert database.query(
        "SELECT COUNT(*) AS n FROM episode_memories"
    )[0]["n"] == 0
