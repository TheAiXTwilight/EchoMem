from __future__ import annotations

import sqlite3
from pathlib import Path

from backend.storage.db import Database


EXPECTED_TABLES = {
    "memories",
    "settings",
    "events",
    "schema_migrations",
    "memory_episodes",
    "episode_memories",
    "memory_entities",
    "daily_summaries",
    "storage_repairs",
    "day_maintenance",
}

EXPECTED_INDEXES = {
    "idx_memories_ts",
    "idx_memories_day",
    "idx_memories_app",
    "idx_events_ts",
    "idx_episodes_time",
    "idx_episodes_day",
    "idx_episodes_app",
    "idx_episodes_type",
    "idx_episode_memories_memory",
    "idx_episode_memories_time",
    "idx_entities_blind_token",
    "idx_entities_memory",
    "idx_entities_episode",
    "idx_daily_summaries_day",
    "idx_storage_repairs_type",
    "idx_day_maintenance_created",
}


def _names(db: Database, kind: str) -> set[str]:
    rows = db.query(
        "SELECT name FROM sqlite_master "
        "WHERE type = ? AND name NOT LIKE 'sqlite_%'",
        (kind,),
    )
    return {str(row["name"]) for row in rows}


def test_new_database_has_universal_memory_schema(tmp_path: Path) -> None:
    db = Database(tmp_path / "echomem-test.db")

    assert EXPECTED_TABLES <= _names(db, "table")
    assert EXPECTED_INDEXES <= _names(db, "index")

    versions = db.query(
        "SELECT version, name FROM schema_migrations ORDER BY version"
    )
    assert versions == [
        {
            "version": 1,
            "name": "universal_memory_foundation",
        },
        {
            "version": 2,
            "name": "encrypted_memory_titles",
        },
        {
            "version": 3,
            "name": "storage_repair_queue",
        },
        {
            "version": 4,
            "name": "day_maintenance_queue",
        },
    ]


def test_migration_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "echomem-test.db"

    first = Database(path)
    first_versions = first.query(
        "SELECT version, name FROM schema_migrations ORDER BY version"
    )

    second = Database(path)
    second_versions = second.query(
        "SELECT version, name FROM schema_migrations ORDER BY version"
    )

    assert first_versions == second_versions
    assert second_versions == [
        {
            "version": 1,
            "name": "universal_memory_foundation",
        },
        {
            "version": 2,
            "name": "encrypted_memory_titles",
        },
        {
            "version": 3,
            "name": "storage_repair_queue",
        },
        {
            "version": 4,
            "name": "day_maintenance_queue",
        },
    ]


def test_existing_memory_survives_migration(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"

    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE memories (
            id           TEXT PRIMARY KEY,
            ts           REAL NOT NULL,
            day          TEXT NOT NULL,
            app          TEXT,
            title        TEXT,
            caption      TEXT,
            text_blob    TEXT,
            phash        TEXT,
            frame_path   TEXT,
            encrypted    INTEGER NOT NULL DEFAULT 0,
            sensitive    INTEGER NOT NULL DEFAULT 0,
            dropped      INTEGER NOT NULL DEFAULT 0,
            drop_reason  TEXT,
            engine       TEXT,
            model        TEXT,
            duration_ms  INTEGER
        );

        CREATE TABLE settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at REAL NOT NULL
        );

        CREATE TABLE events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            kind TEXT NOT NULL,
            detail TEXT
        );
        """
    )
    conn.execute(
        """
        INSERT INTO memories (
            id, ts, day, app, title, caption, text_blob, phash,
            frame_path, encrypted, sensitive, dropped, drop_reason,
            engine, model, duration_ms
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "legacy-memory",
            1000.0,
            "2026-01-01",
            "Safari",
            "Existing title",
            "",
            "encrypted-text",
            "abcd",
            "frame.jpg.enc",
            1,
            0,
            0,
            None,
            "rapidocr:primary",
            "",
            123,
        ),
    )
    conn.commit()
    conn.close()

    db = Database(path)
    row = db.get_memory("legacy-memory")

    assert row is not None
    assert row["title"] == "Existing title"
    assert row["text_blob"] == "encrypted-text"
    assert row["encrypted"] == 1
    assert row["dropped"] == 0
    assert EXPECTED_TABLES <= _names(db, "table")


def test_episode_membership_enforces_foreign_keys(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "echomem-test.db")

    db.upsert_memory(
        {
            "id": "memory-1",
            "ts": 1000.0,
            "day": "2026-01-01",
            "app": "Safari",
            "title": "Article",
            "caption": "A safe article.",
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
    )

    with db.write() as conn:
        conn.execute(
            """
            INSERT INTO memory_episodes (
                id, started_ts, ended_ts, day, app, content_type,
                title_blob, summary_blob, confidence,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "episode-1",
                1000.0,
                1000.0,
                "2026-01-01",
                "Safari",
                "web",
                None,
                None,
                1.0,
                1000.0,
                1000.0,
            ),
        )
        conn.execute(
            """
            INSERT INTO episode_memories (
                episode_id, memory_id, sequence_number, captured_ts
            ) VALUES (?, ?, ?, ?)
            """,
            ("episode-1", "memory-1", 0, 1000.0),
        )

    rows = db.query(
        "SELECT episode_id, memory_id FROM episode_memories"
    )
    assert rows == [
        {
            "episode_id": "episode-1",
            "memory_id": "memory-1",
        }
    ]

    db.delete_memory("memory-1")

    assert db.query(
        "SELECT * FROM episode_memories WHERE memory_id = ?",
        ("memory-1",),
    ) == []
