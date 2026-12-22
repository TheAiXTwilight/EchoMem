"""Reconcile SQLite metadata, encrypted frames, and LanceDB rows."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..storage.db import Database, db
from ..storage.vector import VectorStore, store


class StorageReconciler:
    def __init__(
        self,
        *,
        database: Database = db,
        vectors: VectorStore = store,
    ) -> None:
        self._database = database
        self._vectors = vectors

    def reconcile(self) -> dict[str, int]:
        """Repair queued and discovered cross-store inconsistencies."""
        sqlite_ids = {
            str(row["id"])
            for row in self._database.query(
                """
                SELECT id
                FROM memories
                WHERE dropped = 0
                  AND sensitive = 0
                """
            )
        }
        vector_ids = self._vectors.all_ids()

        queued_existing = {
            (
                str(row["repair_type"]),
                str(row["memory_id"]),
            )
            for row in self._database.list_storage_repairs(
                limit=10000
            )
        }

        discovered_missing = sqlite_ids - vector_ids
        for memory_id in discovered_missing:
            key = (
                "sqlite_without_vector",
                memory_id,
            )
            if key not in queued_existing:
                self._database.enqueue_storage_repair(
                    repair_type="sqlite_without_vector",
                    memory_id=memory_id,
                    error_type="discovered_at_reconcile",
                )

        vector_orphans = vector_ids - sqlite_ids
        removed_vector_orphans = 0

        for memory_id in vector_orphans:
            if self._vectors.delete(memory_id):
                removed_vector_orphans += 1

        repaired_sqlite = 0
        completed_vector_wipes = 0
        cleared_repairs = 0
        failed_repairs = 0

        # Refresh after orphan deletion. A queued repair may already have been
        # resolved by a successful retry before startup.
        vector_ids = self._vectors.all_ids()

        for repair in self._database.list_storage_repairs(
            limit=10000
        ):
            repair_id = int(repair["id"])
            repair_type = str(repair["repair_type"])
            memory_id = str(repair["memory_id"])

            if repair_type == "vector_wipe_required":
                try:
                    self._vectors.wipe()
                    self._database.clear_storage_repair(
                        repair_id
                    )
                    completed_vector_wipes += 1
                    cleared_repairs += 1
                    vector_ids = set()
                except Exception as exc:
                    self._database.mark_storage_repair_failed(
                        repair_id,
                        error_type=type(exc).__name__,
                    )
                    failed_repairs += 1
                continue

            if repair_type != "sqlite_without_vector":
                self._database.mark_storage_repair_failed(
                    repair_id,
                    error_type="unsupported_repair_type",
                )
                failed_repairs += 1
                continue

            record = self._database.get_memory(memory_id)

            # Already repaired or successfully retried.
            if record is None or memory_id in vector_ids:
                self._database.clear_storage_repair(
                    repair_id
                )
                cleared_repairs += 1
                continue

            try:
                frame_path = str(
                    record.get("frame_path") or ""
                )
                if frame_path:
                    _safe_unlink(Path(frame_path))

                removed = self._database.delete_memory(
                    memory_id
                )
                if not removed:
                    raise RuntimeError(
                        "metadata compensation incomplete"
                    )

                self._database.clear_storage_repair(
                    repair_id
                )
                repaired_sqlite += 1
                cleared_repairs += 1
            except Exception as exc:
                self._database.mark_storage_repair_failed(
                    repair_id,
                    error_type=type(exc).__name__,
                )
                failed_repairs += 1

        return {
            "discovered_sqlite_without_vector": len(
                discovered_missing
            ),
            "removed_vector_orphans": removed_vector_orphans,
            "repaired_sqlite_rows": repaired_sqlite,
            "completed_vector_wipes": completed_vector_wipes,
            "cleared_repairs": cleared_repairs,
            "failed_repairs": failed_repairs,
            "remaining_repairs": len(
                self._database.list_storage_repairs(
                    limit=10000
                )
            ),
        }


def _safe_unlink(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except Exception:
        # The repair remains queued if metadata cleanup later fails. A missing
        # frame is not required for referential database consistency.
        pass


storage_reconciler = StorageReconciler()
