"""Versioned SQLite schema migrations for EchoMem.

Migrations are append-only and idempotent. Existing memory rows and encrypted
assets are never rewritten implicitly.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str


MIGRATIONS: tuple[Migration, ...] = (
    Migration(
        version=1,
        name="universal_memory_foundation",
        sql="""
        CREATE TABLE IF NOT EXISTS memory_episodes (
            id             TEXT PRIMARY KEY,
            started_ts     REAL NOT NULL,
            ended_ts       REAL NOT NULL,
            day            TEXT NOT NULL,
            app            TEXT,
            content_type   TEXT NOT NULL DEFAULT 'unknown',
            title_blob     TEXT,
            summary_blob   TEXT,
            confidence     REAL NOT NULL DEFAULT 0.0
                           CHECK(confidence >= 0.0 AND confidence <= 1.0),
            created_at     REAL NOT NULL,
            updated_at     REAL NOT NULL,
            CHECK(ended_ts >= started_ts)
        );

        CREATE INDEX IF NOT EXISTS idx_episodes_time
            ON memory_episodes(started_ts DESC, ended_ts DESC);
        CREATE INDEX IF NOT EXISTS idx_episodes_day
            ON memory_episodes(day);
        CREATE INDEX IF NOT EXISTS idx_episodes_app
            ON memory_episodes(app);
        CREATE INDEX IF NOT EXISTS idx_episodes_type
            ON memory_episodes(content_type);

        CREATE TABLE IF NOT EXISTS episode_memories (
            episode_id      TEXT NOT NULL,
            memory_id       TEXT NOT NULL,
            sequence_number INTEGER NOT NULL DEFAULT 0,
            captured_ts     REAL NOT NULL,
            PRIMARY KEY(episode_id, memory_id),
            FOREIGN KEY(episode_id)
                REFERENCES memory_episodes(id)
                ON DELETE CASCADE,
            FOREIGN KEY(memory_id)
                REFERENCES memories(id)
                ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_episode_memories_memory
            ON episode_memories(memory_id);
        CREATE INDEX IF NOT EXISTS idx_episode_memories_time
            ON episode_memories(episode_id, captured_ts, sequence_number);

        CREATE TABLE IF NOT EXISTS memory_entities (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            memory_id     TEXT,
            episode_id    TEXT,
            entity_type   TEXT NOT NULL,
            blind_token   TEXT NOT NULL,
            value_blob    TEXT,
            confidence    REAL NOT NULL DEFAULT 0.0
                          CHECK(confidence >= 0.0 AND confidence <= 1.0),
            created_at    REAL NOT NULL,
            FOREIGN KEY(memory_id)
                REFERENCES memories(id)
                ON DELETE CASCADE,
            FOREIGN KEY(episode_id)
                REFERENCES memory_episodes(id)
                ON DELETE CASCADE,
            CHECK(memory_id IS NOT NULL OR episode_id IS NOT NULL)
        );

        CREATE INDEX IF NOT EXISTS idx_entities_blind_token
            ON memory_entities(entity_type, blind_token);
        CREATE INDEX IF NOT EXISTS idx_entities_memory
            ON memory_entities(memory_id);
        CREATE INDEX IF NOT EXISTS idx_entities_episode
            ON memory_entities(episode_id);

        CREATE TABLE IF NOT EXISTS daily_summaries (
            day             TEXT NOT NULL,
            category        TEXT NOT NULL,
            summary_blob    TEXT NOT NULL,
            episode_count   INTEGER NOT NULL DEFAULT 0,
            memory_count    INTEGER NOT NULL DEFAULT 0,
            created_at      REAL NOT NULL,
            updated_at      REAL NOT NULL,
            PRIMARY KEY(day, category)
        );

        CREATE INDEX IF NOT EXISTS idx_daily_summaries_day
            ON daily_summaries(day);
        """,
    ),
    Migration(
        version=2,
        name="encrypted_memory_titles",
        # Applied conditionally in apply_migrations because SQLite does not
        # support ADD COLUMN IF NOT EXISTS.
        sql="",
    ),
    Migration(
        version=3,
        name="storage_repair_queue",
        sql="""
        CREATE TABLE IF NOT EXISTS storage_repairs (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            repair_type TEXT NOT NULL,
            memory_id   TEXT NOT NULL,
            attempts    INTEGER NOT NULL DEFAULT 0,
            last_error  TEXT,
            created_at  REAL NOT NULL,
            updated_at  REAL NOT NULL,
            UNIQUE(repair_type, memory_id)
        );

        CREATE INDEX IF NOT EXISTS idx_storage_repairs_type
            ON storage_repairs(repair_type, created_at);
        """,
    ),
    Migration(
        version=4,
        name="day_maintenance_queue",
        sql="""
        CREATE TABLE IF NOT EXISTS day_maintenance (
            day         TEXT PRIMARY KEY,
            reason      TEXT NOT NULL,
            attempts    INTEGER NOT NULL DEFAULT 0,
            last_error  TEXT,
            created_at  REAL NOT NULL,
            updated_at  REAL NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_day_maintenance_created
            ON day_maintenance(created_at);
        """,
    ),
)


def apply_migrations(conn: sqlite3.Connection) -> list[Migration]:
    """Apply every unapplied migration and return those applied now."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version    INTEGER PRIMARY KEY,
            name       TEXT NOT NULL UNIQUE,
            applied_at REAL NOT NULL
        )
        """
    )

    rows = conn.execute(
        "SELECT version FROM schema_migrations"
    ).fetchall()
    applied_versions = {int(row[0]) for row in rows}
    applied_now: list[Migration] = []

    for migration in MIGRATIONS:
        if migration.version in applied_versions:
            continue

        # Version 2 needs a conditional column addition because SQLite does
        # not provide ALTER TABLE ADD COLUMN IF NOT EXISTS.
        if migration.version == 2:
            columns = {
                str(row[1])
                for row in conn.execute(
                    "PRAGMA table_info(memories)"
                ).fetchall()
            }
            if "title_blob" not in columns:
                conn.execute(
                    "ALTER TABLE memories "
                    "ADD COLUMN title_blob TEXT"
                )
        else:
            # Migration SQL uses IF NOT EXISTS so interrupted application can
            # safely resume before the version row is recorded.
            conn.executescript(migration.sql)

        conn.execute(
            """
            INSERT OR IGNORE INTO schema_migrations (
                version,
                name,
                applied_at
            ) VALUES (?, ?, ?)
            """,
            (
                migration.version,
                migration.name,
                time.time(),
            ),
        )
        applied_now.append(migration)

    return applied_now
