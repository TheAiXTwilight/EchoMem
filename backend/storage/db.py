"""SQLite metadata store.

LanceDB holds vectors; SQLite holds the human-readable metadata, the day
buckets used for retention, and the encrypted text columns. Keeping them
separate means a vector index rebuild never touches primary records.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator

from ..core.config import settings
from .migrations import apply_migrations

logger = logging.getLogger("echomem.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
    id           TEXT PRIMARY KEY,
    ts           REAL NOT NULL,
    day          TEXT NOT NULL,
    app          TEXT,
    title        TEXT,
    title_blob   TEXT,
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
CREATE INDEX IF NOT EXISTS idx_memories_ts   ON memories(ts DESC);
CREATE INDEX IF NOT EXISTS idx_memories_day  ON memories(day);
CREATE INDEX IF NOT EXISTS idx_memories_app  ON memories(app);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    ts       REAL NOT NULL,
    kind     TEXT NOT NULL,
    detail   TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts DESC);
"""

_WRITER = threading.Lock()


class Database:
    """Thread-safe SQLite wrapper (all heavy work runs in an executor)."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path else settings.db_dir / "echomem.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._initialise()

    # ------------------------------------------------------------ connection
    def _connection(self) -> sqlite3.Connection:
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=15.0, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            self._local.conn = conn
        return conn

    def _initialise(self) -> None:
        with _WRITER, self._connection() as conn:
            conn.executescript(SCHEMA)
            applied = apply_migrations(conn)

        if applied:
            logger.info(
                "sqlite migrations applied",
                extra={
                    "echomem": {
                        "path": str(self.path),
                        "versions": [
                            migration.version
                            for migration in applied
                        ],
                    }
                },
            )

        logger.info(
            "sqlite ready",
            extra={"echomem": {"path": str(self.path)}},
        )

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        with _WRITER:
            conn = self._connection()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        cur = self._connection().execute(sql, tuple(params))
        rows = cur.fetchall()
        cur.close()
        return [dict(row) for row in rows]

    # -------------------------------------------------------------- memories
    def upsert_memory(self, row: dict[str, Any]) -> None:
        columns = (
            "id", "ts", "day", "app", "title", "title_blob",
            "caption", "text_blob", "phash",
            "frame_path", "encrypted", "sensitive", "dropped", "drop_reason",
            "engine", "model", "duration_ms",
        )
        data = {key: row.get(key) for key in columns}
        placeholders = ", ".join(f":{key}" for key in columns)
        updates = ", ".join(f"{key}=excluded.{key}" for key in columns if key != "id")
        with self.write() as conn:
            conn.execute(
                f"INSERT INTO memories ({', '.join(columns)}) VALUES ({placeholders}) "
                f"ON CONFLICT(id) DO UPDATE SET {updates}",
                data,
            )

    def get_memory(self, memory_id: str) -> dict[str, Any] | None:
        rows = self.query("SELECT * FROM memories WHERE id = ?", (memory_id,))
        return rows[0] if rows else None

    def list_titles_for_backfill(
        self,
        *,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Return legacy titles requiring encryption or removal."""
        return self.query(
            """
            SELECT id, title, sensitive, dropped
            FROM memories
            WHERE COALESCE(title, '') != ''
            ORDER BY ts ASC, id ASC
            LIMIT ?
            """,
            (int(limit),),
        )

    def store_encrypted_title(
        self,
        *,
        memory_id: str,
        title_blob: str,
    ) -> None:
        """Store encrypted title before clearing its plaintext."""
        with self.write() as conn:
            cur = conn.execute(
                """
                UPDATE memories
                SET title_blob = ?, title = ''
                WHERE id = ?
                  AND sensitive = 0
                  AND dropped = 0
                """,
                (title_blob, memory_id),
            )
            if cur.rowcount != 1:
                raise ValueError(
                    "memory is missing or not privacy-approved"
                )

    def clear_unsafe_title(self, memory_id: str) -> None:
        """Remove plaintext title from a dropped or sensitive audit row."""
        with self.write() as conn:
            conn.execute(
                """
                UPDATE memories
                SET title = '', title_blob = NULL
                WHERE id = ?
                  AND (sensitive = 1 OR dropped = 1)
                """,
                (memory_id,),
            )

    def delete_memory(self, memory_id: str) -> bool:
        with self.write() as conn:
            cur = conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
            return cur.rowcount > 0

    def list_memories(
        self,
        limit: int = 50,
        offset: int = 0,
        app: str | None = None,
        day: str | None = None,
        include_dropped: bool = False,
    ) -> list[dict[str, Any]]:
        clauses, params = [], []
        if not include_dropped:
            clauses.append("dropped = 0")
        if app:
            clauses.append("app LIKE ?")
            params.append(f"%{app}%")
        if day:
            clauses.append("day = ?")
            params.append(day)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return self.query(
            f"SELECT * FROM memories {where} ORDER BY ts DESC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        )

    def count_memories(self, include_dropped: bool = False) -> int:
        where = "" if include_dropped else "WHERE dropped = 0"
        rows = self.query(f"SELECT COUNT(*) AS n FROM memories {where}")
        return int(rows[0]["n"])

    def stats(self) -> dict[str, Any]:
        rows = self.query(
            """
            SELECT
              COUNT(*)                                   AS total,
              SUM(CASE WHEN dropped = 0 THEN 1 ELSE 0 END) AS stored,
              SUM(CASE WHEN dropped = 1 THEN 1 ELSE 0 END) AS dropped,
              SUM(CASE WHEN sensitive = 1 THEN 1 ELSE 0 END) AS sensitive,
              MIN(ts) AS first_ts,
              MAX(ts) AS last_ts
            FROM memories
            """
        )
        apps = self.query(
            "SELECT app, COUNT(*) AS n FROM memories WHERE dropped = 0 "
            "GROUP BY app ORDER BY n DESC LIMIT 10"
        )
        days = self.query(
            "SELECT day, COUNT(*) AS n FROM memories WHERE dropped = 0 "
            "GROUP BY day ORDER BY day DESC LIMIT 14"
        )
        data = dict(rows[0])
        data["top_apps"] = apps
        data["recent_days"] = days
        return data

    def list_persisted_frame_paths(self) -> list[str]:
        """Return internal encrypted-frame paths for secure deletion."""
        return [
            str(row["frame_path"])
            for row in self.query(
                """
                SELECT frame_path
                FROM memories
                WHERE COALESCE(frame_path, '') != ''
                """
            )
        ]

    def wipe_memory_state(self) -> dict[str, int]:
        """Atomically erase all memory-derived SQLite state."""
        with self.write() as conn:
            counts = {
                "memories": int(
                    conn.execute(
                        "SELECT COUNT(*) FROM memories"
                    ).fetchone()[0]
                ),
                "episodes": int(
                    conn.execute(
                        "SELECT COUNT(*) FROM memory_episodes"
                    ).fetchone()[0]
                ),
                "memberships": int(
                    conn.execute(
                        "SELECT COUNT(*) FROM episode_memories"
                    ).fetchone()[0]
                ),
                "entities": int(
                    conn.execute(
                        "SELECT COUNT(*) FROM memory_entities"
                    ).fetchone()[0]
                ),
                "daily_summaries": int(
                    conn.execute(
                        "SELECT COUNT(*) FROM daily_summaries"
                    ).fetchone()[0]
                ),
            }

            conn.execute("DELETE FROM memory_entities")
            conn.execute("DELETE FROM episode_memories")
            conn.execute("DELETE FROM daily_summaries")
            conn.execute("DELETE FROM memory_episodes")
            conn.execute("DELETE FROM memories")
            conn.execute("DELETE FROM storage_repairs")
            conn.execute("DELETE FROM day_maintenance")
            conn.execute("DELETE FROM events")

            return counts

    def wipe(self) -> int:
        with self.write() as conn:
            cur = conn.execute("SELECT COUNT(*) AS n FROM memories")
            count = int(cur.fetchone()[0])
            conn.execute("DELETE FROM memories")
            return count

    def all_ids(self) -> list[str]:
        return [row["id"] for row in self.query("SELECT id FROM memories")]

    def list_memories_for_episode_planning(
        self,
        *,
        day: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return minimal retained metadata in deterministic time order."""
        if day:
            return self.query(
                """
                SELECT
                    id,
                    ts,
                    day,
                    app,
                    title,
                    title_blob,
                    sensitive,
                    dropped
                FROM memories
                WHERE dropped = 0
                  AND sensitive = 0
                  AND day = ?
                ORDER BY ts ASC, id ASC
                """,
                (day,),
            )

        return self.query(
            """
            SELECT
                id,
                ts,
                day,
                app,
                title,
                title_blob,
                sensitive,
                dropped
            FROM memories
            WHERE dropped = 0
              AND sensitive = 0
            ORDER BY ts ASC, id ASC
            """
        )

    # ------------------------------------------------------------- episodes
    def upsert_episode(self, row: dict[str, Any]) -> None:
        columns = (
            "id",
            "started_ts",
            "ended_ts",
            "day",
            "app",
            "content_type",
            "title_blob",
            "summary_blob",
            "confidence",
            "created_at",
            "updated_at",
        )
        data = {key: row.get(key) for key in columns}
        placeholders = ", ".join(f":{key}" for key in columns)
        updates = ", ".join(
            f"{key}=excluded.{key}"
            for key in columns
            if key not in ("id", "created_at")
        )

        with self.write() as conn:
            conn.execute(
                f"INSERT INTO memory_episodes "
                f"({', '.join(columns)}) "
                f"VALUES ({placeholders}) "
                f"ON CONFLICT(id) DO UPDATE SET {updates}",
                data,
            )

    def get_episode(
        self,
        episode_id: str,
    ) -> dict[str, Any] | None:
        rows = self.query(
            "SELECT * FROM memory_episodes WHERE id = ?",
            (episode_id,),
        )
        return rows[0] if rows else None

    def list_episodes(
        self,
        *,
        start_ts: float | None = None,
        end_ts: float | None = None,
        app: str | None = None,
        content_type: str | None = None,
        day: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []

        if start_ts is not None:
            clauses.append("ended_ts >= ?")
            params.append(float(start_ts))
        if end_ts is not None:
            clauses.append("started_ts <= ?")
            params.append(float(end_ts))
        if app:
            clauses.append("app LIKE ?")
            params.append(f"%{app}%")
        if content_type:
            clauses.append("content_type = ?")
            params.append(content_type)
        if day:
            clauses.append("day = ?")
            params.append(day)

        where = (
            f"WHERE {' AND '.join(clauses)}"
            if clauses
            else ""
        )
        return self.query(
            f"SELECT * FROM memory_episodes "
            f"{where} "
            f"ORDER BY started_ts DESC "
            f"LIMIT ? OFFSET ?",
            (*params, int(limit), int(offset)),
        )

    def search_episodes(
        self,
        *,
        start_day: str | None = None,
        end_day: str | None = None,
        app: str | None = None,
        content_type: str | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        """Search indexed episode metadata without decrypting content."""
        clauses: list[str] = []
        params: list[Any] = []

        if start_day:
            clauses.append("day >= ?")
            params.append(start_day)
        if end_day:
            clauses.append("day <= ?")
            params.append(end_day)
        if app:
            clauses.append("app LIKE ?")
            params.append(f"%{app}%")
        if content_type:
            clauses.append("content_type = ?")
            params.append(content_type)

        where = (
            f"WHERE {' AND '.join(clauses)}"
            if clauses
            else ""
        )

        return self.query(
            f"""
            SELECT *
            FROM memory_episodes
            {where}
            ORDER BY started_ts DESC
            LIMIT ?
            """,
            (*params, min(max(int(limit), 1), 5000)),
        )

    def map_memories_to_episodes(
        self,
        memory_ids: list[str],
    ) -> dict[str, set[str]]:
        """Batch-resolve vector memory rows to internal episodes."""
        cleaned = list(
            dict.fromkeys(
                str(memory_id)
                for memory_id in memory_ids
                if str(memory_id)
            )
        )
        if not cleaned:
            return {}

        placeholders = ", ".join(
            "?" for _ in cleaned
        )
        rows = self.query(
            f"""
            SELECT memory_id, episode_id
            FROM episode_memories
            WHERE memory_id IN ({placeholders})
            """,
            cleaned,
        )

        mapping: dict[str, set[str]] = {}
        for row in rows:
            memory_id = str(row["memory_id"])
            mapping.setdefault(
                memory_id,
                set(),
            ).add(str(row["episode_id"]))

        return mapping

    def find_episode_ids_for_memories(
        self,
        memory_ids: list[str],
    ) -> set[str]:
        """Resolve internal episode references for exact entity matches."""
        cleaned = [
            str(memory_id)
            for memory_id in memory_ids
            if str(memory_id)
        ]
        if not cleaned:
            return set()

        placeholders = ", ".join(
            "?" for _ in cleaned
        )
        rows = self.query(
            f"""
            SELECT DISTINCT episode_id
            FROM episode_memories
            WHERE memory_id IN ({placeholders})
            """,
            cleaned,
        )
        return {
            str(row["episode_id"])
            for row in rows
        }

    def delete_episode(self, episode_id: str) -> bool:
        with self.write() as conn:
            cur = conn.execute(
                "DELETE FROM memory_episodes WHERE id = ?",
                (episode_id,),
            )
            return cur.rowcount > 0

    def attach_memory_to_episode(
        self,
        *,
        episode_id: str,
        memory_id: str,
        sequence_number: int,
        captured_ts: float,
    ) -> None:
        with self.write() as conn:
            conn.execute(
                """
                INSERT INTO episode_memories (
                    episode_id,
                    memory_id,
                    sequence_number,
                    captured_ts
                ) VALUES (?, ?, ?, ?)
                ON CONFLICT(episode_id, memory_id)
                DO UPDATE SET
                    sequence_number=excluded.sequence_number,
                    captured_ts=excluded.captured_ts
                """,
                (
                    episode_id,
                    memory_id,
                    int(sequence_number),
                    float(captured_ts),
                ),
            )

    def list_episode_memories(
        self,
        episode_id: str,
    ) -> list[dict[str, Any]]:
        return self.query(
            """
            SELECT memories.*
            FROM episode_memories
            JOIN memories
              ON memories.id = episode_memories.memory_id
            WHERE episode_memories.episode_id = ?
            ORDER BY
              episode_memories.sequence_number ASC,
              episode_memories.captured_ts ASC
            """,
            (episode_id,),
        )

    def persist_episode(
        self,
        row: dict[str, Any],
        members: list[tuple[str, int, float]],
    ) -> None:
        """Atomically upsert one episode and replace its memberships."""
        columns = (
            "id",
            "started_ts",
            "ended_ts",
            "day",
            "app",
            "content_type",
            "title_blob",
            "summary_blob",
            "confidence",
            "created_at",
            "updated_at",
        )
        data = {key: row.get(key) for key in columns}
        placeholders = ", ".join(
            f":{key}" for key in columns
        )
        updates = ", ".join(
            f"{key}=excluded.{key}"
            for key in columns
            if key not in ("id", "created_at")
        )

        with self.write() as conn:
            conn.execute(
                f"INSERT INTO memory_episodes "
                f"({', '.join(columns)}) "
                f"VALUES ({placeholders}) "
                f"ON CONFLICT(id) DO UPDATE SET {updates}",
                data,
            )

            # Replace the complete ordered membership set in the same
            # transaction as the episode upsert.
            conn.execute(
                "DELETE FROM episode_memories "
                "WHERE episode_id = ?",
                (data["id"],),
            )

            conn.executemany(
                """
                INSERT INTO episode_memories (
                    episode_id,
                    memory_id,
                    sequence_number,
                    captured_ts
                ) VALUES (?, ?, ?, ?)
                """,
                [
                    (
                        data["id"],
                        memory_id,
                        int(sequence_number),
                        float(captured_ts),
                    )
                    for (
                        memory_id,
                        sequence_number,
                        captured_ts,
                    ) in members
                ],
            )

    def replace_day_episodes(
        self,
        *,
        day: str,
        episodes: list[
            tuple[
                dict[str, Any],
                list[tuple[str, int, float]],
            ]
        ],
    ) -> None:
        """Atomically replace every episode and membership for one day."""
        if not day:
            raise ValueError("day must not be empty")

        columns = (
            "id",
            "started_ts",
            "ended_ts",
            "day",
            "app",
            "content_type",
            "title_blob",
            "summary_blob",
            "confidence",
            "created_at",
            "updated_at",
        )
        placeholders = ", ".join(
            f":{key}" for key in columns
        )

        with self.write() as conn:
            conn.execute(
                "DELETE FROM memory_episodes WHERE day = ?",
                (day,),
            )

            for row, members in episodes:
                data = {
                    key: row.get(key)
                    for key in columns
                }
                if data["day"] != day:
                    raise ValueError(
                        "episode day does not match replacement day"
                    )

                conn.execute(
                    f"INSERT INTO memory_episodes "
                    f"({', '.join(columns)}) "
                    f"VALUES ({placeholders})",
                    data,
                )

                conn.executemany(
                    """
                    INSERT INTO episode_memories (
                        episode_id,
                        memory_id,
                        sequence_number,
                        captured_ts
                    ) VALUES (?, ?, ?, ?)
                    """,
                    [
                        (
                            data["id"],
                            memory_id,
                            int(sequence_number),
                            float(captured_ts),
                        )
                        for (
                            memory_id,
                            sequence_number,
                            captured_ts,
                        ) in members
                    ],
                )

    def replace_day_episodes(
        self,
        *,
        day: str,
        episodes: list[
            tuple[
                dict[str, Any],
                list[tuple[str, int, float]],
            ]
        ],
    ) -> None:
        """Atomically replace every episode and membership for one day."""
        if not day:
            raise ValueError("day must not be empty")

        columns = (
            "id",
            "started_ts",
            "ended_ts",
            "day",
            "app",
            "content_type",
            "title_blob",
            "summary_blob",
            "confidence",
            "created_at",
            "updated_at",
        )
        placeholders = ", ".join(
            f":{key}" for key in columns
        )

        with self.write() as conn:
            conn.execute(
                "DELETE FROM memory_episodes WHERE day = ?",
                (day,),
            )

            for row, members in episodes:
                data = {
                    key: row.get(key)
                    for key in columns
                }
                if data["day"] != day:
                    raise ValueError(
                        "episode day does not match replacement day"
                    )

                conn.execute(
                    f"INSERT INTO memory_episodes "
                    f"({', '.join(columns)}) "
                    f"VALUES ({placeholders})",
                    data,
                )

                conn.executemany(
                    """
                    INSERT INTO episode_memories (
                        episode_id,
                        memory_id,
                        sequence_number,
                        captured_ts
                    ) VALUES (?, ?, ?, ?)
                    """,
                    [
                        (
                            data["id"],
                            memory_id,
                            int(sequence_number),
                            float(captured_ts),
                        )
                        for (
                            memory_id,
                            sequence_number,
                            captured_ts,
                        ) in members
                    ],
                )

    # -------------------------------------------------------------- entities
    def add_entity(
        self,
        *,
        entity_type: str,
        blind_token: str,
        value_blob: str | None,
        confidence: float,
        memory_id: str | None = None,
        episode_id: str | None = None,
        created_at: float | None = None,
    ) -> int:
        if memory_id is None and episode_id is None:
            raise ValueError(
                "an entity must reference a memory or episode"
            )

        created = (
            float(created_at)
            if created_at is not None
            else time.time()
        )

        with self.write() as conn:
            existing = conn.execute(
                """
                SELECT id
                FROM memory_entities
                WHERE entity_type = ?
                  AND blind_token = ?
                  AND memory_id IS ?
                  AND episode_id IS ?
                LIMIT 1
                """,
                (
                    entity_type,
                    blind_token,
                    memory_id,
                    episode_id,
                ),
            ).fetchone()

            if existing is not None:
                return int(existing[0])

            cur = conn.execute(
                """
                INSERT INTO memory_entities (
                    memory_id,
                    episode_id,
                    entity_type,
                    blind_token,
                    value_blob,
                    confidence,
                    created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    memory_id,
                    episode_id,
                    entity_type,
                    blind_token,
                    value_blob,
                    float(confidence),
                    created,
                ),
            )
            return int(cur.lastrowid)

    def find_entities(
        self,
        *,
        entity_type: str,
        blind_token: str,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        return self.query(
            """
            SELECT *
            FROM memory_entities
            WHERE entity_type = ?
              AND blind_token = ?
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (
                entity_type,
                blind_token,
                int(limit),
            ),
        )

    # ------------------------------------------------------- daily summaries
    def replace_daily_summaries(
        self,
        *,
        day: str,
        summaries: list[dict[str, Any]],
    ) -> None:
        """Atomically replace all encrypted summaries for one day."""
        if not day:
            raise ValueError("day must not be empty")

        with self.write() as conn:
            conn.execute(
                "DELETE FROM daily_summaries WHERE day = ?",
                (day,),
            )

            for row in summaries:
                if str(row.get("day") or "") != day:
                    raise ValueError(
                        "summary day does not match replacement day"
                    )

                conn.execute(
                    """
                    INSERT INTO daily_summaries (
                        day,
                        category,
                        summary_blob,
                        episode_count,
                        memory_count,
                        created_at,
                        updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        day,
                        str(row["category"]),
                        str(row["summary_blob"]),
                        int(row["episode_count"]),
                        int(row["memory_count"]),
                        float(row["created_at"]),
                        float(row["updated_at"]),
                    ),
                )

    def upsert_daily_summary(
        self,
        *,
        day: str,
        category: str,
        summary_blob: str,
        episode_count: int,
        memory_count: int,
        created_at: float,
        updated_at: float,
    ) -> None:
        with self.write() as conn:
            conn.execute(
                """
                INSERT INTO daily_summaries (
                    day,
                    category,
                    summary_blob,
                    episode_count,
                    memory_count,
                    created_at,
                    updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(day, category)
                DO UPDATE SET
                    summary_blob=excluded.summary_blob,
                    episode_count=excluded.episode_count,
                    memory_count=excluded.memory_count,
                    updated_at=excluded.updated_at
                """,
                (
                    day,
                    category,
                    summary_blob,
                    int(episode_count),
                    int(memory_count),
                    float(created_at),
                    float(updated_at),
                ),
            )

    def search_daily_summaries(
        self,
        *,
        start_day: str | None = None,
        end_day: str | None = None,
        category: str | None = None,
        limit: int = 5000,
    ) -> list[dict[str, Any]]:
        """Search encrypted summary metadata over a retained date range."""
        clauses: list[str] = []
        params: list[Any] = []

        if start_day:
            clauses.append("day >= ?")
            params.append(start_day)
        if end_day:
            clauses.append("day <= ?")
            params.append(end_day)
        if category:
            clauses.append("category = ?")
            params.append(category)

        where = (
            f"WHERE {' AND '.join(clauses)}"
            if clauses
            else ""
        )

        return self.query(
            f"""
            SELECT *
            FROM daily_summaries
            {where}
            ORDER BY day ASC, category ASC
            LIMIT ?
            """,
            (*params, min(max(int(limit), 1), 10000)),
        )

    def list_daily_summaries(
        self,
        *,
        day: str | None = None,
        category: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []

        if day:
            clauses.append("day = ?")
            params.append(day)
        if category:
            clauses.append("category = ?")
            params.append(category)

        where = (
            f"WHERE {' AND '.join(clauses)}"
            if clauses
            else ""
        )
        return self.query(
            f"SELECT * FROM daily_summaries "
            f"{where} "
            f"ORDER BY day DESC, category ASC "
            f"LIMIT ?",
            (*params, int(limit)),
        )

    def sanitize_legacy_event_details(self) -> int:
        """Remove historical frame titles from persisted event details."""
        with self.write() as conn:
            cur = conn.execute(
                """
                UPDATE events
                SET detail = 'memory stored'
                WHERE kind = 'frame_stored'
                  AND detail != 'memory stored'
                """
            )
            return int(cur.rowcount)

    # ------------------------------------------------------ day maintenance
    def enqueue_day_maintenance(
        self,
        *,
        day: str,
        reason: str,
        error_type: str | None = None,
    ) -> None:
        if not day:
            raise ValueError("day must not be empty")

        now = time.time()
        with self.write() as conn:
            conn.execute(
                """
                INSERT INTO day_maintenance (
                    day,
                    reason,
                    attempts,
                    last_error,
                    created_at,
                    updated_at
                ) VALUES (?, ?, 0, ?, ?, ?)
                ON CONFLICT(day)
                DO UPDATE SET
                    reason=excluded.reason,
                    last_error=excluded.last_error,
                    updated_at=excluded.updated_at
                """,
                (
                    day,
                    reason,
                    error_type,
                    now,
                    now,
                ),
            )

    def list_day_maintenance(
        self,
        *,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        return self.query(
            """
            SELECT *
            FROM day_maintenance
            ORDER BY created_at ASC, day ASC
            LIMIT ?
            """,
            (min(max(int(limit), 1), 10000),),
        )

    def mark_day_maintenance_failed(
        self,
        day: str,
        *,
        error_type: str,
    ) -> None:
        with self.write() as conn:
            conn.execute(
                """
                UPDATE day_maintenance
                SET attempts = attempts + 1,
                    last_error = ?,
                    updated_at = ?
                WHERE day = ?
                """,
                (
                    error_type,
                    time.time(),
                    day,
                ),
            )

    def clear_day_maintenance(
        self,
        day: str,
    ) -> None:
        with self.write() as conn:
            conn.execute(
                "DELETE FROM day_maintenance WHERE day = ?",
                (day,),
            )

    # --------------------------------------------------------------- repairs
    def enqueue_storage_repair(
        self,
        *,
        repair_type: str,
        memory_id: str,
        error_type: str | None = None,
    ) -> None:
        """Queue a content-free internal consistency repair."""
        now = time.time()

        with self.write() as conn:
            conn.execute(
                """
                INSERT INTO storage_repairs (
                    repair_type,
                    memory_id,
                    attempts,
                    last_error,
                    created_at,
                    updated_at
                ) VALUES (?, ?, 0, ?, ?, ?)
                ON CONFLICT(repair_type, memory_id)
                DO UPDATE SET
                    last_error=excluded.last_error,
                    updated_at=excluded.updated_at
                """,
                (
                    repair_type,
                    memory_id,
                    error_type,
                    now,
                    now,
                ),
            )

    def list_storage_repairs(
        self,
        *,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        return self.query(
            """
            SELECT *
            FROM storage_repairs
            ORDER BY created_at ASC, id ASC
            LIMIT ?
            """,
            (min(max(int(limit), 1), 10000),),
        )

    def mark_storage_repair_failed(
        self,
        repair_id: int,
        *,
        error_type: str,
    ) -> None:
        with self.write() as conn:
            conn.execute(
                """
                UPDATE storage_repairs
                SET attempts = attempts + 1,
                    last_error = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    error_type,
                    time.time(),
                    int(repair_id),
                ),
            )

    def clear_storage_repair(
        self,
        repair_id: int,
    ) -> None:
        with self.write() as conn:
            conn.execute(
                "DELETE FROM storage_repairs WHERE id = ?",
                (int(repair_id),),
            )

    # -------------------------------------------------------------- settings
    def get_setting(self, key: str, default: Any = None) -> Any:
        rows = self.query("SELECT value FROM settings WHERE key = ?", (key,))
        if not rows:
            return default
        import json

        try:
            return json.loads(rows[0]["value"])
        except (TypeError, ValueError):
            return rows[0]["value"]

    def set_setting(self, key: str, value: Any) -> None:
        import json

        with self.write() as conn:
            conn.execute(
                "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, json.dumps(value), time.time()),
            )

    def all_settings(self) -> dict[str, Any]:
        return {row["key"]: _coerce(row["value"]) for row in self.query("SELECT key, value FROM settings")}

    # ---------------------------------------------------------------- events
    def log_event(self, kind: str, detail: str | None = None) -> None:
        with self.write() as conn:
            conn.execute("INSERT INTO events (ts, kind, detail) VALUES (?, ?, ?)", (time.time(), kind, detail))

    def recent_events(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.query("SELECT * FROM events ORDER BY ts DESC LIMIT ?", (limit,))


def _coerce(raw: str) -> Any:
    import json

    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return raw


db = Database()


