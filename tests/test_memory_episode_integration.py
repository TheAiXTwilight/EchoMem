from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import backend.services.memory as memory_module
from backend.services.memory import MemoryService
from backend.storage.crypto import Vault
from backend.storage.db import Database


PASSWORD = "correct horse battery staple"


class FakeOCR:
    async def extract(self, path: Path) -> Any:
        return SimpleNamespace(
            text="Safe visible article content",
            engine="fake-ocr",
        )


class FakeRegistry:
    def __init__(self) -> None:
        self.embed_calls = 0

    def get(self, name: str) -> Any:
        if name == "ocr":
            return FakeOCR()
        return None

    async def embed_one(
        self,
        text: str,
    ) -> tuple[list[float], str]:
        self.embed_calls += 1
        return [0.1, 0.2, 0.3], "fake"


class FakeVectorStore:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def add(self, rows: list[dict[str, Any]]) -> int:
        self.rows.extend(rows)
        return len(rows)


class FakeCaptureEntityIndexer:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def index_approved_memory(
        self,
        **kwargs: Any,
    ) -> Any:
        self.calls.append(kwargs)
        return SimpleNamespace(indexed=False)


class FakeEpisodeService:
    def __init__(self) -> None:
        self.days: list[str] = []

    def rebuild_day(self, day: str) -> dict[str, Any]:
        self.days.append(day)
        return {
            "day": day,
            "episodes": 1,
            "memberships": 1,
        }


class AllowGate:
    def check_context(
        self,
        app: str,
        title: str,
        text: str,
    ) -> Any:
        return SimpleNamespace(
            allowed=True,
            reason="allowed",
            matched_rules=[],
        )


class DropGate:
    def check_context(
        self,
        app: str,
        title: str,
        text: str,
    ) -> Any:
        return SimpleNamespace(
            allowed=False,
            reason="deterministic secret",
            matched_rules=["test-secret"],
        )


def _install(
    monkeypatch: Any,
    tmp_path: Path,
    *,
    gate: Any,
) -> tuple[
    Database,
    Vault,
    FakeRegistry,
    FakeVectorStore,
    FakeEpisodeService,
]:
    database = Database(tmp_path / "test.db")
    vault = Vault(
        path=tmp_path / "vault.json",
        iterations=10_000,
    )
    vault.initialise(PASSWORD)

    registry = FakeRegistry()
    vectors = FakeVectorStore()
    episodes = FakeEpisodeService()
    capture_entities = FakeCaptureEntityIndexer()

    monkeypatch.setattr(memory_module, "db", database)
    monkeypatch.setattr(memory_module, "vault", vault)
    monkeypatch.setattr(memory_module, "registry", registry)
    monkeypatch.setattr(memory_module, "store", vectors)
    monkeypatch.setattr(
        memory_module,
        "episode_service",
        episodes,
    )
    monkeypatch.setattr(
        memory_module,
        "capture_entity_indexer",
        capture_entities,
    )
    monkeypatch.setattr(memory_module, "gate", gate)

    monkeypatch.setattr(
        memory_module.settings,
        "capture_store_frames",
        False,
    )
    monkeypatch.setattr(
        memory_module.settings,
        "encrypt_frames_at_rest",
        True,
    )
    monkeypatch.setattr(
        memory_module.settings,
        "encrypt_text_at_rest",
        True,
    )

    return database, vault, registry, vectors, episodes


def test_safe_ingestion_encrypts_title_then_updates_episode(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    (
        database,
        vault,
        registry,
        vectors,
        episodes,
    ) = _install(
        monkeypatch,
        tmp_path,
        gate=AllowGate(),
    )

    frame = tmp_path / "frame.jpg"
    frame.write_bytes(b"fake-image")

    result = asyncio.run(
        MemoryService().ingest_frame(
            frame_path=frame,
            app="Safari",
            title="Private article title",
            phash="abcd",
        )
    )

    assert result["stored"] is True
    assert result["episode_updated"] is True
    assert result["episode_count"] == 1
    assert registry.embed_calls == 1
    assert len(vectors.rows) == 1
    assert "title" not in vectors.rows[0]
    assert len(episodes.days) == 1

    rows = database.query(
        "SELECT * FROM memories"
    )
    assert len(rows) == 1

    row = rows[0]
    assert row["title"] == ""
    assert row["title_blob"]
    assert (
        vault.decrypt_text(row["title_blob"])
        == "Private article title"
    )
    assert row["text_blob"]
    assert row["dropped"] == 0
    assert row["sensitive"] == 0

    stored_events = database.query(
        """
        SELECT detail
        FROM events
        WHERE kind = 'frame_stored'
        """
    )
    assert stored_events == [{"detail": "Safari"}]


def test_privacy_drop_never_embeds_vectors_or_builds_episode(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    (
        database,
        _,
        registry,
        vectors,
        episodes,
    ) = _install(
        monkeypatch,
        tmp_path,
        gate=DropGate(),
    )

    frame = tmp_path / "frame.jpg"
    frame.write_bytes(b"fake-image")

    result = asyncio.run(
        MemoryService().ingest_frame(
            frame_path=frame,
            app="Browser",
            title="Sensitive authentication title",
            phash="abcd",
        )
    )

    assert result["stored"] is False
    assert result["dropped"] is True
    assert registry.embed_calls == 0
    assert vectors.rows == []
    assert episodes.days == []

    rows = database.query(
        "SELECT * FROM memories"
    )
    assert len(rows) == 1

    row = rows[0]
    assert row["title"] == ""
    assert row["title_blob"] is None
    assert row["caption"] == ""
    assert row["text_blob"] is None
    assert row["frame_path"] == ""
    assert row["dropped"] == 1
    assert row["sensitive"] == 1


class FailingEpisodeService:
    def rebuild_day(self, day: str) -> dict[str, Any]:
        raise RuntimeError("simulated episode failure")


def test_episode_failure_preserves_safely_stored_memory(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    (
        database,
        vault,
        registry,
        vectors,
        _,
    ) = _install(
        monkeypatch,
        tmp_path,
        gate=AllowGate(),
    )
    monkeypatch.setattr(
        memory_module,
        "episode_service",
        FailingEpisodeService(),
    )

    frame = tmp_path / "frame.jpg"
    frame.write_bytes(b"fake-image")

    result = asyncio.run(
        MemoryService().ingest_frame(
            frame_path=frame,
            app="Safari",
            title="Private article title",
            phash="abcd",
        )
    )

    assert result["stored"] is True
    assert result["episode_updated"] is False
    assert result["episode_count"] == 0
    assert registry.embed_calls == 1
    assert len(vectors.rows) == 1

    rows = database.query(
        "SELECT * FROM memories"
    )
    assert len(rows) == 1
    assert rows[0]["title"] == ""
    assert (
        vault.decrypt_text(rows[0]["title_blob"])
        == "Private article title"
    )

    failures = database.query(
        """
        SELECT detail
        FROM events
        WHERE kind = 'episode_rebuild_failed'
        """
    )
    assert failures == [{"detail": "RuntimeError"}]

    # The error record must not contain the title, caption, memory identifier,
    # filesystem path, or exception message.
    persisted = str(failures[0]["detail"])
    assert "Private article title" not in persisted
    assert "Safe visible article content" not in persisted
    assert "simulated episode failure" not in persisted


class FailingVectorStore:
    def add(self, rows):
        raise RuntimeError("simulated vector failure")


def test_vector_failure_removes_sqlite_memory_and_skips_episode(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    (
        database,
        _,
        registry,
        _,
        episodes,
    ) = _install(
        monkeypatch,
        tmp_path,
        gate=AllowGate(),
    )
    monkeypatch.setattr(
        memory_module,
        "store",
        FailingVectorStore(),
    )

    frame = tmp_path / "frame.jpg"
    frame.write_bytes(b"fake-image")

    result = asyncio.run(
        MemoryService().ingest_frame(
            frame_path=frame,
            app="Safari",
            title="Safe article",
            phash="abcd",
        )
    )

    assert result["stored"] is False
    assert result["dropped"] is True
    assert result["reason"] == "vector storage failed"
    assert registry.embed_calls == 1
    assert episodes.days == []

    assert database.query(
        "SELECT COUNT(*) AS n FROM memories"
    )[0]["n"] == 0
    assert database.query(
        "SELECT COUNT(*) AS n FROM memory_entities"
    )[0]["n"] == 0
    assert database.query(
        "SELECT COUNT(*) AS n FROM memory_episodes"
    )[0]["n"] == 0


def test_vector_failure_removes_encrypted_frame(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    (
        database,
        _,
        _,
        _,
        _,
    ) = _install(
        monkeypatch,
        tmp_path,
        gate=AllowGate(),
    )
    monkeypatch.setattr(
        memory_module,
        "store",
        FailingVectorStore(),
    )
    monkeypatch.setattr(
        memory_module.settings,
        "capture_store_frames",
        True,
    )
    monkeypatch.setattr(
        memory_module.settings,
        "encrypt_frames_at_rest",
        True,
    )

    frame = tmp_path / "frame.jpg"
    frame.write_bytes(b"fake-image")

    result = asyncio.run(
        MemoryService().ingest_frame(
            frame_path=frame,
            app="Safari",
            title="Safe article",
            phash="abcd",
        )
    )

    assert result["stored"] is False
    assert result["reason"] == "vector storage failed"
    assert not frame.exists()
    assert list(tmp_path.glob("*.enc")) == []
    assert database.query(
        "SELECT COUNT(*) AS n FROM memories"
    )[0]["n"] == 0
