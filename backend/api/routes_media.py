"""Speech endpoints: faster-whisper transcription and Kokoro synthesis."""

from __future__ import annotations

import logging
import shutil
import uuid
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, JSONResponse

from ..audio.player import player
from ..core.config import settings
from ..models.registry import registry
from .schemas import TTSRequest, TTSResponse

logger = logging.getLogger("echomem.api.media")

router = APIRouter(prefix="/api", tags=["media"])

AUDIO_SUFFIXES = {".wav", ".mp3", ".m4a", ".flac", ".ogg", ".opus", ".webm"}


# ------------------------------------------------------------------- speech-to-text
@router.post("/stt")
async def transcribe(
    file: UploadFile = File(..., description="Audio clip to transcribe"),
    language: str | None = Form(default=None),
) -> dict:
    """Transcribe uploaded audio with local faster-whisper."""
    engine = registry.get("stt")
    if engine is None:
        raise HTTPException(
            status_code=503,
            detail=(
                "faster-whisper unavailable: "
                f"{registry.health.get('stt', {}).get('detail', 'not installed')}"
            ),
        )

    suffix = Path(file.filename or "audio.wav").suffix.lower()
    if suffix not in AUDIO_SUFFIXES:
        raise HTTPException(status_code=415, detail=f"unsupported audio type {suffix!r}")

    settings.audio_dir.mkdir(parents=True, exist_ok=True)
    target = settings.audio_dir / f"upload-{uuid.uuid4().hex}{suffix}"
    with target.open("wb") as handle:
        shutil.copyfileobj(file.file, handle)
    await file.close()

    try:
        result = await engine.transcribe_file(target, language=language)
    except Exception as exc:
        logger.error(
            "transcription failed: %s",
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=500,
            detail="Local transcription failed.",
        ) from exc
    finally:
        try:
            target.unlink(missing_ok=True)
        except Exception:
            pass
    return {"text": result.get("text", ""), **{k: v for k, v in result.items() if k != "text"}}


# ------------------------------------------------------------------- text-to-speech
@router.post("/tts", response_model=TTSResponse)
async def synthesise(payload: TTSRequest) -> TTSResponse:
    """Synthesise speech with local Kokoro-82M and return a playable URL."""
    engine = registry.get("tts")
    if engine is None:
        raise HTTPException(
            status_code=503,
            detail=f"TTS unavailable: {registry.health.get('tts', {}).get('detail', 'not installed')}",
        )
    settings.audio_dir.mkdir(parents=True, exist_ok=True)
    out_path = settings.audio_dir / f"tts-{uuid.uuid4().hex}.wav"
    try:
        synth = await engine.synth(payload.text, voice=payload.voice, speed=payload.speed, out_path=out_path)
    except Exception as exc:
        logger.error(
            "speech synthesis failed: %s",
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=500,
            detail="Local speech synthesis failed.",
        ) from exc

    played = False
    if payload.play:
        try:
            await player.play(Path(synth["path"]))
            played = True
        except Exception as exc:
            logger.warning("playback failed: %s", exc)

    return TTSResponse(
        engine=str(synth.get("engine")),
        voice=str(synth.get("voice")),
        sample_rate=int(synth.get("sample_rate", settings.tts_sample_rate)),
        duration_s=float(synth.get("duration_s", 0.0)),
        url=f"/api/audio/{Path(str(synth.get('path'))).name}",
        played=played,
    )


@router.get("/tts/voices")
async def voices() -> dict:
    """Available Kokoro voices plus the currently selected one.

    The catalogue is a property of the Kokoro-82M release (54 voices), not of
    the runtime, so it is reported even when the weights are not yet present.
    """
    from ..models.tts import VOICES

    engine = registry.get("tts")
    available: list[str] = []
    if engine is not None and hasattr(engine, "describe"):
        available = list(engine.describe().get("voices", []))
    return {
        "engine": getattr(engine, "name", None),
        "mode": registry.mode("tts"),
        "voice": settings.tts_voice,
        "voices": available or list(VOICES),
    }


@router.get("/audio/{filename}")
async def get_audio(filename: str) -> FileResponse:
    """Serve a synthesised WAV clip (localhost only)."""
    safe = Path(filename).name
    path = settings.audio_dir / safe
    if not path.exists() or path.parent != settings.audio_dir:
        raise HTTPException(status_code=404, detail="audio not found")
    return FileResponse(path, media_type="audio/wav", filename=safe)


@router.get("/audio")
async def list_audio(limit: int = Query(default=20, ge=1, le=200)) -> dict:
    settings.audio_dir.mkdir(parents=True, exist_ok=True)
    clips = sorted(settings.audio_dir.glob("*.wav"), key=lambda p: p.stat().st_mtime, reverse=True)
    return {
        "clips": [
            {
                "name": clip.name,
                "url": f"/api/audio/{clip.name}",
                "bytes": clip.stat().st_size,
                "modified": clip.stat().st_mtime,
            }
            for clip in clips[:limit]
        ]
    }


