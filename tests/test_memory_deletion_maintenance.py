from pathlib import Path
from types import SimpleNamespace

import backend.services.memory as memory_module
from backend.services.memory import MemoryService
from backend.storage.crypto import Vault
from backend.storage.db import Database


PASSWORD = "correct horse battery staple"


class FakeVectors:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    def delete(self, memory_id: str) -> bool:
        self.deleted.append(memory_id)
        return True


class FakeMaintenance:
    def __init__(self) -> None:
        self.calls = 0

    def process_pending(self):
        self.calls += 1
        return {
            "queued": 1,
            "completed": 1,
            "failed": 0,
            "remaining": 0,
        }


def _memory(memory_id: str) -> dict:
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
        "frame_path": "",
        "encrypted": 0,
        "sensitive": 0,
        "dropped": 0,
        "drop_reason": None,
        "engine": "test",
        "model": "",
        "duration_ms": 1,
    }


def test_unlocked_delete_processes_day_immediately(
    tmp_path: Path,
    monkeypatch,
) -> None:
    database = Database(tmp_path / "test.db")
    vault = Vault(
        path=tmp_path / "vault.json",
        iterations=10_000,
    )
    vault.initialise(PASSWORD)
    vectors = FakeVectors()
    maintenance = FakeMaintenance()

    database.upsert_memory(_memory("m1"))

    monkeypatch.setattr(memory_module, "db", database)
    monkeypatch.setattr(memory_module, "vault", vault)
    monkeypatch.setattr(memory_module, "store", vectors)
    monkeypatch.setattr(
        memory_module,
        "day_maintenance_service",
        maintenance,
    )

    assert MemoryService().delete("m1") is True
    assert vectors.deleted == ["m1"]
    assert database.get_memory("m1") is None
    assert maintenance.calls == 1


def test_locked_delete_leaves_day_queued(
    tmp_path: Path,
    monkeypatch,
) -> None:
    database = Database(tmp_path / "test.db")
    vault = Vault(
        path=tmp_path / "vault.json",
        iterations=10_000,
    )
    vault.initialise(PASSWORD)
    vault.lock()

    vectors = FakeVectors()
    maintenance = FakeMaintenance()
    database.upsert_memory(_memory("m1"))

    monkeypatch.setattr(memory_module, "db", database)
    monkeypatch.setattr(memory_module, "vault", vault)
    monkeypatch.setattr(memory_module, "store", vectors)
    monkeypatch.setattr(
        memory_module,
        "day_maintenance_service",
        maintenance,
    )

    assert MemoryService().delete("m1") is True
    assert maintenance.calls == 0
    assert len(database.list_day_maintenance()) == 1
