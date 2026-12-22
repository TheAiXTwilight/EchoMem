from __future__ import annotations

from pathlib import Path

from backend.storage.vector import VectorStore


def _row(memory_id: str, title: str) -> dict:
    return {
        "id": memory_id,
        "vector": [0.1, 0.2, 0.3],
        "ts": 1000.0,
        "day": "2026-01-01",
        "app": "Safari",
        "title": title,
    }


def _titles(store: VectorStore) -> list[str]:
    table = store.table.to_arrow()
    return [
        str(value or "")
        for value in table.column("title").to_pylist()
    ]


def test_new_vector_rows_never_store_titles(
    tmp_path: Path,
) -> None:
    store = VectorStore(
        uri=tmp_path / "lancedb",
        dim=3,
    )

    store.add(
        [
            _row(
                "memory-1",
                "Private browser title",
            )
        ]
    )

    assert store.count() == 1
    assert _titles(store) == [""]


def test_existing_vector_titles_can_be_sanitized_without_row_loss(
    tmp_path: Path,
) -> None:
    store = VectorStore(
        uri=tmp_path / "lancedb",
        dim=3,
    )

    # Insert a legacy row directly to simulate the old schema behavior.
    store.table.add(
        [
            _row(
                "legacy-1",
                "Legacy private title",
            ),
            _row(
                "legacy-2",
                "",
            ),
        ]
    )

    result = store.sanitize_titles()

    assert result == {
        "rows": 2,
        "titles_before": 1,
        "titles_after": 0,
    }
    assert store.count() == 2
    assert _titles(store) == ["", ""]

    second = store.sanitize_titles()
    assert second == {
        "rows": 2,
        "titles_before": 0,
        "titles_after": 0,
    }


def test_table_name_helper_supports_current_api() -> None:
    from backend.storage.vector import _table_names

    class Result:
        tables = ["memories", "other"]

    class Connection:
        def list_tables(self):
            return Result()

    assert _table_names(Connection()) == {
        "memories",
        "other",
    }


def test_table_name_helper_supports_legacy_api() -> None:
    from backend.storage.vector import _table_names

    class Connection:
        def table_names(self):
            return ["memories"]

    assert _table_names(Connection()) == {
        "memories",
    }
