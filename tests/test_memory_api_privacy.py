from backend.api.routes_memory import (
    _public_memory,
    _public_search_result,
    _public_stats,
)


def test_public_memory_excludes_storage_metadata() -> None:
    public = _public_memory(
        {
            "id": "internal",
            "ts": 1000.0,
            "day": "2026-01-01",
            "app": "Safari",
            "title": "Article",
            "caption": "Safe evidence",
            "text_blob": "ciphertext",
            "title_blob": "ciphertext",
            "frame_path": "/private/frame.enc",
            "phash": "hash",
            "engine": "internal-engine",
            "model": "internal-model",
            "encrypted": 1,
            "sensitive": 0,
            "dropped": 0,
            "duration_ms": 100,
        }
    )

    assert public == {
        "ts": 1000.0,
        "day": "2026-01-01",
        "app": "Safari",
        "title": "Article",
        "caption": "Safe evidence",
        "encrypted": 1,
        "sensitive": 0,
        "dropped": 0,
        "duration_ms": 100,
    }


def test_public_search_sanitizes_hits() -> None:
    public = _public_search_result(
        {
            "query": "test",
            "mode": "semantic",
            "hits": [
                {
                    "id": "internal",
                    "frame_path": "/private/frame.enc",
                    "app": "Terminal",
                    "caption": "Safe evidence",
                }
            ],
        }
    )

    assert public == {
        "query": "test",
        "mode": "semantic",
        "hits": [
            {
                "app": "Terminal",
                "caption": "Safe evidence",
            }
        ],
    }


def test_public_stats_remove_vector_uri() -> None:
    public = _public_stats(
        {
            "total": 10,
            "stored": 8,
            "vector_rows": 8,
            "vector_store": {
                "backend": "lancedb",
                "uri": "/private/database/path",
                "dim": 768,
                "rows": 8,
                "index": "flat",
            },
        }
    )

    assert public["total"] == 10
    assert public["vector_rows"] == 8
    assert "uri" not in public["vector_store"]
    assert public["vector_store"]["dim"] == 768
