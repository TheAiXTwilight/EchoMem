from pathlib import Path

from backend.storage.db import Database


def test_day_maintenance_queue_is_idempotent(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "test.db")

    database.enqueue_day_maintenance(
        day="2026-01-01",
        reason="memory_deleted",
    )
    database.enqueue_day_maintenance(
        day="2026-01-01",
        reason="memory_deleted_again",
        error_type="RuntimeError",
    )

    rows = database.list_day_maintenance()

    assert len(rows) == 1
    assert rows[0]["day"] == "2026-01-01"
    assert rows[0]["reason"] == (
        "memory_deleted_again"
    )
    assert rows[0]["last_error"] == "RuntimeError"
    assert rows[0]["attempts"] == 0


def test_day_maintenance_failure_and_clear(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "test.db")

    database.enqueue_day_maintenance(
        day="2026-01-01",
        reason="memory_deleted",
    )
    database.mark_day_maintenance_failed(
        "2026-01-01",
        error_type="VaultLockedError",
    )

    row = database.list_day_maintenance()[0]
    assert row["attempts"] == 1
    assert row["last_error"] == "VaultLockedError"

    database.clear_day_maintenance(
        "2026-01-01"
    )
    assert database.list_day_maintenance() == []
