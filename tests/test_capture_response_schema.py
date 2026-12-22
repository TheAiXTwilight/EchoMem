from backend.api.schemas import FrameIngestResponse


def test_frame_response_contains_only_operational_fields() -> None:
    response = FrameIngestResponse(
        stored=True,
        dropped=False,
        app="TextEdit",
        encrypted=True,
        embed_mode="ollama",
        vector_dim=768,
        entity_indexed=False,
        episode_updated=True,
        episode_count=2,
        latency_ms=123,
    )

    data = response.model_dump()

    assert data == {
        "stored": True,
        "dropped": False,
        "reason": None,
        "app": "TextEdit",
        "encrypted": True,
        "embed_mode": "ollama",
        "vector_dim": 768,
        "entity_indexed": False,
        "episode_updated": True,
        "episode_count": 2,
        "latency_ms": 123,
    }

    for forbidden in (
        "id",
        "memory_id",
        "episode_id",
        "title",
        "caption",
        "ocr_text",
        "frame_path",
        "path",
        "phash",
    ):
        assert forbidden not in data


def test_frame_failure_response_exposes_no_content() -> None:
    response = FrameIngestResponse(
        stored=False,
        dropped=True,
        reason="deterministic privacy match",
    )

    data = response.model_dump()

    assert data["stored"] is False
    assert data["dropped"] is True
    assert data["reason"] == "deterministic privacy match"
    assert set(data) == {
        "stored",
        "dropped",
        "reason",
        "app",
        "encrypted",
        "embed_mode",
        "vector_dim",
        "entity_indexed",
        "episode_updated",
        "episode_count",
        "latency_ms",
    }
