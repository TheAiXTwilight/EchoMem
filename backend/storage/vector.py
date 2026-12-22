"""LanceDB vector store for semantic memory retrieval.

v1 uses a flat (brute-force) index — exact at the scale of a personal memory
timeline and it keeps RAM flat. ``IVF-PQ`` is post-v1 (see FUTURE_WORK.md).
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import Any, Sequence

import lancedb
import pyarrow as pa

from ..core.config import settings

logger = logging.getLogger("echomem.vector")

TABLE_NAME = "memories"


def _table_names(connection: Any) -> set[str]:
    """Return table names across current and older LanceDB releases."""
    list_tables = getattr(
        connection,
        "list_tables",
        None,
    )
    if callable(list_tables):
        result = list_tables()
        names = getattr(result, "tables", result)
        return {
            str(name)
            for name in names
        }

    # Compatibility only for older LanceDB versions.
    return {
        str(name)
        for name in connection.table_names()
    }


def _schema(dim: int) -> pa.Schema:
    return pa.schema(
        [
            pa.field("id", pa.string()),
            pa.field("vector", pa.list_(pa.float32(), dim)),
            pa.field("ts", pa.float64()),
            pa.field("day", pa.string()),
            pa.field("app", pa.string()),
            pa.field("title", pa.string()),
        ]
    )


class VectorStore:
    """Thin, defensive wrapper around a single LanceDB table."""

    def __init__(self, uri: Path | None = None, dim: int | None = None) -> None:
        self.uri = Path(uri) if uri else settings.db_dir / "lancedb"
        self.dim = int(dim or settings.embed_dim)
        self.uri.mkdir(parents=True, exist_ok=True)
        self._db = lancedb.connect(str(self.uri))
        self._table = None
        self.open()

    # ------------------------------------------------------------- lifecycle
    @property
    def table(self):
        if self._table is None:
            self.open()
        return self._table

    def open(self) -> None:
        try:
            if TABLE_NAME in _table_names(self._db):
                self._table = self._db.open_table(TABLE_NAME)
            else:
                empty = pa.Table.from_pylist([], schema=_schema(self.dim))
                self._table = self._db.create_table(TABLE_NAME, data=empty, exist_ok=True)
        except Exception as exc:  # pragma: no cover - storage-specific
            logger.error("lancedb open failed", extra={"echomem": {"error": str(exc)}})
            raise
        logger.info(
            "lancedb ready",
            extra={"echomem": {"uri": str(self.uri), "dim": self.dim, "rows": self.count()}},
        )

    def close(self) -> None:
        self._table = None

    # ---------------------------------------------------------------- writes
    def add(self, rows: Sequence[dict[str, Any]]) -> int:
        """Add rows. Each row needs ``id`` and a ``vector`` of length ``dim``."""
        if not rows:
            return 0
        clean = []
        for row in rows:
            vec = [float(x) for x in row["vector"]]
            if len(vec) != self.dim:
                raise ValueError(f"vector length {len(vec)} != configured dim {self.dim}")
            clean.append(
                {
                    "id": str(row["id"]),
                    "vector": vec,
                    "ts": float(row.get("ts", 0.0)),
                    "day": str(row.get("day", "")),
                    "app": str(row.get("app", "") or ""),
                    # Human-readable titles belong only in encrypted SQLite.
                    "title": "",
                }
            )
        self.table.add(clean)
        return len(clean)

    def sanitize_titles(self) -> dict[str, int]:
        """Clear legacy plaintext titles while preserving vectors and rows."""
        rows = self.count()
        if rows == 0:
            return {
                "rows": 0,
                "titles_before": 0,
                "titles_after": 0,
            }

        before_values = (
            self.table.to_arrow()
            .column("title")
            .to_pylist()
        )
        titles_before = sum(
            1 for value in before_values
            if str(value or "")
        )

        if titles_before:
            self.table.update(
                where="title IS NOT NULL AND title != ''",
                values={"title": ""},
            )

        after_values = (
            self.table.to_arrow()
            .column("title")
            .to_pylist()
        )
        titles_after = sum(
            1 for value in after_values
            if str(value or "")
        )

        if titles_after:
            raise RuntimeError(
                "LanceDB title sanitization was incomplete"
            )

        return {
            "rows": rows,
            "titles_before": titles_before,
            "titles_after": titles_after,
        }

    def delete(self, memory_id: str) -> bool:
        try:
            before = self.count()
            self.table.delete(f"id = '{_escape(memory_id)}'")
            return self.count() < before
        except Exception as exc:  # pragma: no cover
            logger.warning("lancedb delete failed", extra={"echomem": {"error": str(exc)}})
            return False

    def wipe(self) -> None:
        """Drop and recreate the table (used by 'forget everything')."""
        try:
            self._db.drop_table(TABLE_NAME)
        except Exception:
            pass
        try:
            shutil.rmtree(self.uri / f"{TABLE_NAME}.lance", ignore_errors=True)
        except Exception:
            pass
        self._table = None
        self.open()

    # ----------------------------------------------------------------- reads
    def all_ids(self) -> set[str]:
        """Return internal vector-row IDs for consistency reconciliation."""
        if self.count() == 0:
            return set()

        values = (
            self.table.to_arrow()
            .column("id")
            .to_pylist()
        )
        return {
            str(value)
            for value in values
            if value is not None
        }

    def count(self) -> int:
        try:
            return int(self.table.count_rows())
        except Exception:
            return 0

    def search(
        self,
        vector: Sequence[float],
        limit: int = 6,
        where: str | None = None,
    ) -> list[dict[str, Any]]:
        """Brute-force cosine-ish (L2) search; returns rows with ``_distance``."""
        if self.count() == 0:
            return []
        query = self.table.search([float(x) for x in vector]).limit(int(limit))
        if where:
            query = query.where(where, prefilter=True)
        try:
            rows = query.to_list()
        except AttributeError:  # older lancedb releases
            rows = query.to_pandas().to_dict("records")  # type: ignore[union-attr]
        for row in rows:
            row.pop("vector", None)
        return rows

    def health(self) -> dict[str, Any]:
        return {
            "backend": "lancedb",
            "uri": str(self.uri),
            "dim": self.dim,
            "rows": self.count(),
            "index": "flat (brute force)",
        }


def _escape(value: str) -> str:
    return value.replace("'", "''")


store = VectorStore()


