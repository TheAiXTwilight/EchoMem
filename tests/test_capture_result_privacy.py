from backend.capture.service import _safe_capture_result


def test_capture_result_removes_content_and_internal_fields() -> None:
    safe = _safe_capture_result(
        {
            "id": "internal-memory-id",
            "frame_path": "/private/frame.enc",
            "phash": "opaque-hash",
            "ocr_text": "private visible text",
            "caption": "private caption",
            "title": "private title",
            "stored": True,
            "dropped": False,
            "app": "TextEdit",
            "encrypted": True,
            "embed_mode": "ollama",
            "vector_dim": 768,
            "entity_indexed": False,
            "episode_updated": True,
            "episode_count": 2,
            "latency_ms": 123,
        }
    )

    assert safe == {
        "stored": True,
        "dropped": False,
        "app": "TextEdit",
        "encrypted": True,
        "embed_mode": "ollama",
        "vector_dim": 768,
        "entity_indexed": False,
        "episode_updated": True,
        "episode_count": 2,
        "latency_ms": 123,
    }


def test_capture_result_preserves_safe_failure_reason() -> None:
    safe = _safe_capture_result(
        {
            "id": "internal",
            "stored": False,
            "dropped": True,
            "reason": "deterministic privacy match",
            "ocr_text": "must not be returned",
        }
    )

    assert safe == {
        "stored": False,
        "dropped": True,
        "reason": "deterministic privacy match",
    }


def test_none_capture_result_remains_none() -> None:
    assert _safe_capture_result(None) is None
