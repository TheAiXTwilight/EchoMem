from __future__ import annotations

from pathlib import Path

import pytest

from backend.services.episode_builder import (
    EpisodePersister,
    EpisodePlanner,
)
from backend.storage.crypto import Vault, VaultLockedError
from backend.storage.db import Database


PASSWORD = "correct horse battery staple"


def _memory(
    memory_id: str,
    ts: float,
    *,
    title: str = "Example article",
    sensitive: int = 0,
    dropped: int = 0,
) -> dict:
    return {
        "id": memory_id,
        "ts": ts,
        "day": "2026-01-01",
        "app": "Safari",
        "title": title,
        "caption": "",
        "text_blob": "encrypted-caption",
        "phash": memory_id,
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


def _components(
    tmp_path: Path,
) -> tuple[Database, Vault, EpisodePlanner, EpisodePersister]:
    database = Database(tmp_path / "test.db")
    vault = Vault(
        path=tmp_path / "vault.json",
        iterations=10_000,
    )
    vault.initialise(PASSWORD)
    planner = EpisodePlanner(max_gap_s=300.0)
    persister = EpisodePersister(
        database=database,
        vault=vault,
    )
    return database, vault, planner, persister


def test_persist_encrypts_episode_metadata(tmp_path: Path) -> None:
    database, vault, planner, persister = _components(tmp_path)
    rows = [
        _memory("m1", 1000.0, title="Private article title"),
        _memory("m2", 1010.0, title="Another article"),
    ]
    for row in rows:
        database.upsert_memory(row)

    planned = planner.plan(rows)[0]
    persister.persist(planned)

    stored = database.get_episode(planned.episode_id)
    assert stored is not None
    assert "Private article title" not in stored["title_blob"]
    assert "Safari" not in stored["summary_blob"]
    assert (
        vault.decrypt_text(stored["title_blob"])
        == "Private article title"
    )
    assert (
        vault.decrypt_text(stored["summary_blob"])
        == "2 browsing captures in Safari."
    )


def test_persist_preserves_member_order(tmp_path: Path) -> None:
    database, _, planner, persister = _components(tmp_path)
    rows = [
        _memory("m1", 1000.0),
        _memory("m2", 1010.0),
        _memory("m3", 1020.0),
    ]
    for row in rows:
        database.upsert_memory(row)

    planned = planner.plan(reversed(rows))[0]
    persister.persist(planned)

    members = database.list_episode_memories(
        planned.episode_id
    )
    assert [row["id"] for row in members] == [
        "m1",
        "m2",
        "m3",
    ]


def test_persist_is_idempotent_and_supports_growth(
    tmp_path: Path,
) -> None:
    database, vault, planner, persister = _components(tmp_path)
    first_rows = [
        _memory("m1", 1000.0),
        _memory("m2", 1010.0),
    ]
    for row in first_rows:
        database.upsert_memory(row)

    initial = planner.plan(first_rows)[0]
    persister.persist(initial)
    persister.persist(initial)

    third = _memory("m3", 1020.0)
    database.upsert_memory(third)
    extended = planner.plan([*first_rows, third])[0]
    assert extended.episode_id == initial.episode_id

    persister.persist(extended)

    episodes = database.query(
        "SELECT * FROM memory_episodes"
    )
    members = database.list_episode_memories(
        initial.episode_id
    )

    assert len(episodes) == 1
    assert [row["id"] for row in members] == [
        "m1",
        "m2",
        "m3",
    ]
    assert episodes[0]["ended_ts"] == 1020.0
    assert (
        vault.decrypt_text(episodes[0]["summary_blob"])
        == "3 browsing captures in Safari."
    )


def test_privacy_change_aborts_before_any_write(
    tmp_path: Path,
) -> None:
    database, _, planner, persister = _components(tmp_path)
    rows = [
        _memory("m1", 1000.0),
        _memory("m2", 1010.0),
    ]
    for row in rows:
        database.upsert_memory(row)

    planned = planner.plan(rows)[0]

    changed = dict(rows[1])
    changed["sensitive"] = 1
    changed["dropped"] = 1
    changed["drop_reason"] = "later privacy decision"
    database.upsert_memory(changed)

    with pytest.raises(ValueError, match="privacy-approved"):
        persister.persist(planned)

    assert database.query(
        "SELECT COUNT(*) AS n FROM memory_episodes"
    )[0]["n"] == 0
    assert database.query(
        "SELECT COUNT(*) AS n FROM episode_memories"
    )[0]["n"] == 0


def test_locked_vault_aborts_before_any_write(
    tmp_path: Path,
) -> None:
    database, vault, planner, persister = _components(tmp_path)
    row = _memory("m1", 1000.0)
    database.upsert_memory(row)
    planned = planner.plan([row])[0]
    vault.lock()

    with pytest.raises(VaultLockedError):
        persister.persist(planned)

    assert database.query(
        "SELECT COUNT(*) AS n FROM memory_episodes"
    )[0]["n"] == 0
    assert database.query(
        "SELECT COUNT(*) AS n FROM episode_memories"
    )[0]["n"] == 0
