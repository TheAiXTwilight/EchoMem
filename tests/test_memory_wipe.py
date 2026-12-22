from pathlib import Path

import backend.services.memory as memory_module
from backend.services.memory import MemoryService
from backend.storage.db import Database


class FakeVectors:
    def __init__(self) -> None:
        self.rows = 1

    def wipe(self) -> None:
        self.rows = 0

    def count(self) -> int:
        return self.rows


def _memory(memory_id: str, frame_path: str) -> dict:
    return {
        "id": memory_id,
        "ts": 1000.0,
        "day": "2026-01-01",
        "app": "Safari",
        "title": "",
        "title_blob": "encrypted-title",
        "caption": "",
        "text_blob": "encrypted-caption",
        "phash": memory_id,
        "frame_path": frame_path,
        "encrypted": 1,
        "sensitive": 0,
        "dropped": 0,
        "drop_reason": None,
        "engine": "test",
        "model": "",
        "duration_ms": 1,
    }


def test_complete_wipe_removes_all_memory_state(
    tmp_path: Path,
    monkeypatch,
) -> None:
    database = Database(tmp_path / "test.db")
    vectors = FakeVectors()

    frame = tmp_path / "frame.jpg.enc"
    frame.write_bytes(b"encrypted")
    database.upsert_memory(
        _memory("m1", str(frame))
    )
    database.upsert_episode(
        {
            "id": "e1",
            "started_ts": 1000.0,
            "ended_ts": 1010.0,
            "day": "2026-01-01",
            "app": "Safari",
            "content_type": "browsing",
            "title_blob": "encrypted",
            "summary_blob": "encrypted",
            "confidence": 0.9,
            "created_at": 1000.0,
            "updated_at": 1010.0,
        }
    )
    database.attach_memory_to_episode(
        episode_id="e1",
        memory_id="m1",
        sequence_number=0,
        captured_ts=1000.0,
    )
    database.add_entity(
        entity_type="conversation",
        blind_token="opaque",
        value_blob="encrypted",
        confidence=0.8,
        memory_id="m1",
    )
    database.upsert_daily_summary(
        day="2026-01-01",
        category="browsing",
        summary_blob="encrypted",
        episode_count=1,
        memory_count=1,
        created_at=1000.0,
        updated_at=1000.0,
    )
    database.enqueue_storage_repair(
        repair_type="sqlite_without_vector",
        memory_id="pending",
    )
    database.enqueue_day_maintenance(
        day="2026-01-01",
        reason="test",
    )
    database.log_event("frame_stored", "memory stored")
    database.set_setting("capture_enabled", False)

    monkeypatch.setattr(memory_module, "db", database)
    monkeypatch.setattr(memory_module, "store", vectors)

    result = MemoryService().wipe()

    assert result["deleted"] == 1
    assert result["episodes_deleted"] == 1
    assert result["memberships_deleted"] == 1
    assert result["entities_deleted"] == 1
    assert result["summaries_deleted"] == 1
    assert result["frames_deleted"] == 1
    assert result["vector_rows"] == 0
    assert not frame.exists()

    for table in (
        "memories",
        "memory_episodes",
        "episode_memories",
        "memory_entities",
        "daily_summaries",
        "storage_repairs",
        "day_maintenance",
        "events",
    ):
        assert database.query(
            f"SELECT COUNT(*) AS n FROM {table}"
        )[0]["n"] == 0

    # Application configuration is not memory evidence and must survive.
    assert database.get_setting(
        "capture_enabled"
    ) is False


def test_frame_deletion_failure_aborts_metadata_wipe(
    tmp_path: Path,
    monkeypatch,
) -> None:
    database = Database(tmp_path / "test.db")
    vectors = FakeVectors()

    frame_directory = tmp_path / "not-a-file"
    frame_directory.mkdir()
    database.upsert_memory(
        _memory("m1", str(frame_directory))
    )

    monkeypatch.setattr(memory_module, "db", database)
    monkeypatch.setattr(memory_module, "store", vectors)

    try:
        MemoryService().wipe()
    except RuntimeError as exc:
        assert "frame deletion" in str(exc)
    else:
        raise AssertionError(
            "wipe succeeded despite frame deletion failure"
        )

    assert database.get_memory("m1") is not None
    assert vectors.count() == 1


class FailingWipeVectors(FakeVectors):
    def wipe(self) -> None:
        raise RuntimeError(
            "simulated vector wipe failure"
        )


def test_failed_vector_wipe_persists_global_repair_marker(
    tmp_path: Path,
    monkeypatch,
) -> None:
    database = Database(tmp_path / "test.db")
    vectors = FailingWipeVectors()

    database.upsert_memory(
        _memory("m1", "")
    )

    monkeypatch.setattr(memory_module, "db", database)
    monkeypatch.setattr(memory_module, "store", vectors)

    try:
        MemoryService().wipe()
    except RuntimeError as exc:
        assert "vector storage wipe" in str(exc)
    else:
        raise AssertionError(
            "failed vector wipe was reported as success"
        )

    assert database.query(
        "SELECT COUNT(*) AS n FROM memories"
    )[0]["n"] == 0

    repairs = database.list_storage_repairs()
    assert len(repairs) == 1
    assert repairs[0]["repair_type"] == (
        "vector_wipe_required"
    )
    assert repairs[0]["memory_id"] == "*"
