from pathlib import Path

from backend.storage.db import Database


def test_repair_queue_is_idempotent(tmp_path: Path) -> None:
    database = Database(tmp_path / "test.db")

    database.enqueue_storage_repair(
        repair_type="sqlite_without_vector",
        memory_id="memory-1",
        error_type="RuntimeError",
    )
    database.enqueue_storage_repair(
        repair_type="sqlite_without_vector",
        memory_id="memory-1",
        error_type="OperationalError",
    )

    rows = database.list_storage_repairs()

    assert len(rows) == 1
    assert rows[0]["repair_type"] == (
        "sqlite_without_vector"
    )
    assert rows[0]["memory_id"] == "memory-1"
    assert rows[0]["last_error"] == "OperationalError"
    assert rows[0]["attempts"] == 0


def test_repair_failure_and_clear(tmp_path: Path) -> None:
    database = Database(tmp_path / "test.db")

    database.enqueue_storage_repair(
        repair_type="sqlite_without_vector",
        memory_id="memory-1",
    )
    row = database.list_storage_repairs()[0]

    database.mark_storage_repair_failed(
        row["id"],
        error_type="RuntimeError",
    )

    changed = database.list_storage_repairs()[0]
    assert changed["attempts"] == 1
    assert changed["last_error"] == "RuntimeError"

    database.clear_storage_repair(row["id"])
    assert database.list_storage_repairs() == []
