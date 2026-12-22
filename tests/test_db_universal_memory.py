from __future__ import annotations

from pathlib import Path

from backend.storage.db import Database


def _memory(memory_id: str, ts: float = 1000.0) -> dict:
    return {
        "id": memory_id,
        "ts": ts,
        "day": "2026-01-01",
        "app": "Safari",
        "title": "Example article",
        "caption": "Safe visible content.",
        "text_blob": None,
        "phash": "abcd",
        "frame_path": "",
        "encrypted": 0,
        "sensitive": 0,
        "dropped": 0,
        "drop_reason": None,
        "engine": "test",
        "model": "",
        "duration_ms": 1,
    }


def _episode(episode_id: str = "episode-1") -> dict:
    return {
        "id": episode_id,
        "started_ts": 1000.0,
        "ended_ts": 1010.0,
        "day": "2026-01-01",
        "app": "Safari",
        "content_type": "web",
        "title_blob": "encrypted-title",
        "summary_blob": "encrypted-summary",
        "confidence": 0.9,
        "created_at": 1000.0,
        "updated_at": 1010.0,
    }


def test_episode_crud_and_filters(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")

    db.upsert_episode(_episode())

    row = db.get_episode("episode-1")
    assert row is not None
    assert row["app"] == "Safari"
    assert row["content_type"] == "web"
    assert row["title_blob"] == "encrypted-title"

    rows = db.list_episodes(
        start_ts=900.0,
        end_ts=1100.0,
        app="Safari",
        content_type="web",
    )
    assert [item["id"] for item in rows] == ["episode-1"]

    changed = _episode()
    changed["ended_ts"] = 1050.0
    changed["summary_blob"] = "updated-encrypted-summary"
    changed["updated_at"] = 1050.0
    db.upsert_episode(changed)

    updated = db.get_episode("episode-1")
    assert updated is not None
    assert updated["ended_ts"] == 1050.0
    assert updated["summary_blob"] == "updated-encrypted-summary"


def test_attach_memory_orders_episode_members(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    db.upsert_episode(_episode())
    db.upsert_memory(_memory("memory-1", 1000.0))
    db.upsert_memory(_memory("memory-2", 1005.0))

    db.attach_memory_to_episode(
        episode_id="episode-1",
        memory_id="memory-2",
        sequence_number=1,
        captured_ts=1005.0,
    )
    db.attach_memory_to_episode(
        episode_id="episode-1",
        memory_id="memory-1",
        sequence_number=0,
        captured_ts=1000.0,
    )

    rows = db.list_episode_memories("episode-1")
    assert [item["id"] for item in rows] == [
        "memory-1",
        "memory-2",
    ]


def test_blind_entity_lookup_is_idempotent(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    db.upsert_episode(_episode())
    db.upsert_memory(_memory("memory-1"))

    first_id = db.add_entity(
        entity_type="person",
        blind_token="opaque-hmac-token",
        value_blob="encrypted-alice",
        confidence=0.95,
        memory_id="memory-1",
        episode_id="episode-1",
        created_at=1000.0,
    )
    second_id = db.add_entity(
        entity_type="person",
        blind_token="opaque-hmac-token",
        value_blob="encrypted-alice",
        confidence=0.95,
        memory_id="memory-1",
        episode_id="episode-1",
        created_at=1000.0,
    )

    assert first_id == second_id

    rows = db.find_entities(
        entity_type="person",
        blind_token="opaque-hmac-token",
    )
    assert len(rows) == 1
    assert rows[0]["memory_id"] == "memory-1"
    assert rows[0]["episode_id"] == "episode-1"
    assert rows[0]["value_blob"] == "encrypted-alice"


def test_daily_summary_upsert_and_lookup(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")

    db.upsert_daily_summary(
        day="2026-01-01",
        category="browsing",
        summary_blob="encrypted-summary-v1",
        episode_count=2,
        memory_count=5,
        created_at=1000.0,
        updated_at=1000.0,
    )
    db.upsert_daily_summary(
        day="2026-01-01",
        category="browsing",
        summary_blob="encrypted-summary-v2",
        episode_count=3,
        memory_count=7,
        created_at=1000.0,
        updated_at=1100.0,
    )

    rows = db.list_daily_summaries(
        day="2026-01-01",
        category="browsing",
    )

    assert len(rows) == 1
    assert rows[0]["summary_blob"] == "encrypted-summary-v2"
    assert rows[0]["episode_count"] == 3
    assert rows[0]["memory_count"] == 7
    assert rows[0]["created_at"] == 1000.0
    assert rows[0]["updated_at"] == 1100.0
