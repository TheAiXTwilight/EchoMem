from __future__ import annotations

from pathlib import Path

from backend.services.storage_repair import StorageReconciler
from backend.storage.db import Database
from backend.storage.vector import VectorStore


def _memory(
    memory_id: str,
    *,
    frame_path: str = "",
) -> dict:
    return {
        "id": memory_id,
        "ts": 1000.0,
        "day": "2026-01-01",
        "app": "Safari",
        "title": "",
        "title_blob": None,
        "caption": "",
        "text_blob": None,
        "phash": memory_id,
        "frame_path": frame_path,
        "encrypted": 1 if frame_path else 0,
        "sensitive": 0,
        "dropped": 0,
        "drop_reason": None,
        "engine": "test",
        "model": "",
        "duration_ms": 1,
    }


def _vector(memory_id: str) -> dict:
    return {
        "id": memory_id,
        "vector": [0.1, 0.2, 0.3],
        "ts": 1000.0,
        "day": "2026-01-01",
        "app": "Safari",
    }


def _components(tmp_path: Path):
    database = Database(tmp_path / "test.db")
    vectors = VectorStore(
        uri=tmp_path / "lancedb",
        dim=3,
    )
    reconciler = StorageReconciler(
        database=database,
        vectors=vectors,
    )
    return database, vectors, reconciler


def test_missing_vector_removes_sqlite_and_encrypted_frame(
    tmp_path: Path,
) -> None:
    database, _, reconciler = _components(tmp_path)

    frame = tmp_path / "frame.jpg.enc"
    frame.write_bytes(b"encrypted-frame")
    database.upsert_memory(
        _memory(
            "m1",
            frame_path=str(frame),
        )
    )

    result = reconciler.reconcile()

    assert result[
        "discovered_sqlite_without_vector"
    ] == 1
    assert result["repaired_sqlite_rows"] == 1
    assert result["remaining_repairs"] == 0
    assert database.get_memory("m1") is None
    assert not frame.exists()


def test_orphan_vector_is_removed(tmp_path: Path) -> None:
    _, vectors, reconciler = _components(tmp_path)
    vectors.add([_vector("orphan")])

    result = reconciler.reconcile()

    assert result["removed_vector_orphans"] == 1
    assert vectors.count() == 0
    assert result["remaining_repairs"] == 0


def test_resolved_queue_entry_is_cleared_without_deletion(
    tmp_path: Path,
) -> None:
    database, vectors, reconciler = _components(tmp_path)

    database.upsert_memory(_memory("m1"))
    vectors.add([_vector("m1")])
    database.enqueue_storage_repair(
        repair_type="sqlite_without_vector",
        memory_id="m1",
        error_type="earlier-failure",
    )

    result = reconciler.reconcile()

    assert result["repaired_sqlite_rows"] == 0
    assert result["cleared_repairs"] == 1
    assert result["remaining_repairs"] == 0
    assert database.get_memory("m1") is not None
    assert vectors.count() == 1


def test_failed_metadata_compensation_remains_queued(
    tmp_path: Path,
    monkeypatch,
) -> None:
    database, _, reconciler = _components(tmp_path)
    database.upsert_memory(_memory("m1"))

    def fail_delete(memory_id: str) -> bool:
        raise RuntimeError(
            "simulated metadata delete failure"
        )

    monkeypatch.setattr(
        database,
        "delete_memory",
        fail_delete,
    )

    result = reconciler.reconcile()

    assert result[
        "discovered_sqlite_without_vector"
    ] == 1
    assert result["repaired_sqlite_rows"] == 0
    assert result["failed_repairs"] == 1
    assert result["remaining_repairs"] == 1

    rows = database.list_storage_repairs()
    assert len(rows) == 1
    assert rows[0]["attempts"] == 1
    assert rows[0]["last_error"] == "RuntimeError"
    assert database.get_memory("m1") is not None


def test_global_vector_wipe_marker_is_completed(
    tmp_path: Path,
) -> None:
    database, vectors, reconciler = _components(tmp_path)

    vectors.add([_vector("orphan")])
    database.enqueue_storage_repair(
        repair_type="vector_wipe_required",
        memory_id="*",
        error_type="earlier-wipe-failure",
    )

    result = reconciler.reconcile()

    assert result["completed_vector_wipes"] == 1
    assert result["cleared_repairs"] == 1
    assert result["remaining_repairs"] == 0
    assert vectors.count() == 0
