from backend.services.assistant import _safe_sources


def test_safe_sources_remove_internal_metadata() -> None:
    sources = _safe_sources(
        [
            {
                "id": "internal-memory-id",
                "memory_id": "internal-memory-id",
                "episode_id": "internal-episode-id",
                "frame_path": "/private/internal/frame.enc",
                "phash": "opaque-hash",
                "text_blob": "ciphertext",
                "title_blob": "ciphertext",
                "summary_blob": "ciphertext",
                "vector": [0.1, 0.2],
                "app": "Safari",
                "title": "Article",
                "caption": "Safe evidence",
                "day": "2026-12-13",
            }
        ]
    )

    assert sources == [
        {
            "app": "Safari",
            "title": "Article",
            "caption": "Safe evidence",
            "day": "2026-12-13",
        }
    ]


def test_safe_sources_do_not_mutate_model_context() -> None:
    original = {
        "id": "internal",
        "app": "Terminal",
        "caption": "Safe command output",
    }

    sanitized = _safe_sources([original])

    assert "id" in original
    assert "id" not in sanitized[0]
    assert sanitized[0]["caption"] == "Safe command output"


def test_voice_latency_log_block_contains_no_evidence_fields() -> None:
    from pathlib import Path

    source = Path(
        "backend/services/assistant.py"
    ).read_text()

    start = source.index(
        'logger.info(\n'
        '                    "voice answer latency"'
    )
    end = source.index(
        "\n\n                answer = (",
        start,
    )
    block = source[start:end]

    assert '"question"' not in block
    assert '"retrieval_question"' not in block
    assert '"title"' not in block
    assert '"caption"' not in block
    assert '"memory_id"' not in block
    assert '"episode_id"' not in block
    assert '"path"' not in block

    for field in (
        '"retrieval_ms"',
        '"answer_ms"',
        '"total_ms"',
        '"evidence_count"',
        '"generative"',
    ):
        assert field in block
