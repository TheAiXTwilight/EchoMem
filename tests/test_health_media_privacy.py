from pathlib import Path

from backend.api.schemas import TTSResponse


def test_tts_response_has_url_but_no_filesystem_path() -> None:
    response = TTSResponse(
        engine="kokoro",
        voice="test",
        sample_rate=24000,
        duration_s=1.25,
        url="/api/media/audio/test.wav",
        played=False,
    )

    data = response.model_dump()

    assert data["url"].startswith("/api/")
    assert "path" not in data


def test_health_route_does_not_serialize_database_path() -> None:
    source = Path(
        "backend/api/routes_health.py"
    ).read_text()

    assert '"path": str(db.path)' not in source
    assert "'path': str(db.path)" not in source
