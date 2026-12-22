"""Screen-capture control and manual frame ingestion."""

from __future__ import annotations

import logging
import shutil
import uuid
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from ..capture.service import capture_service
from ..core.config import settings
from ..services.memory import memory_service
from .schemas import CaptureControl, FrameIngestResponse

logger = logging.getLogger("echomem.api.capture")

router = APIRouter(prefix="/api/capture", tags=["capture"])

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


@router.get("/status")
async def status() -> dict:
    """Capture loop state and screen backend availability."""
    return capture_service.status()


@router.post("/start")
async def start() -> dict:
    try:
        return await capture_service.start()
    except RuntimeError as exc:
        logger.warning(
            "capture operation unavailable: %s",
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=503,
            detail="Screen capture is unavailable.",
        ) from exc


@router.post("/stop")
async def stop() -> dict:
    return await capture_service.stop()


@router.post("/pause")
async def pause(payload: CaptureControl) -> dict:
    return await capture_service.set_paused(bool(payload.paused))


@router.post("/tick")
async def tick(force: bool = False) -> dict:
    """Run one capture cycle immediately (useful for demos and tests)."""
    try:
        return await capture_service.tick(force=force)
    except RuntimeError as exc:
        logger.warning(
            "capture operation unavailable: %s",
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=503,
            detail="Screen capture is unavailable.",
        ) from exc
    except Exception as exc:
        logger.error(
            "capture tick failed: %s",
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=500,
            detail="The capture request failed.",
        ) from exc


@router.post("/frame", response_model=FrameIngestResponse)
async def ingest_frame(
    file: UploadFile = File(..., description="Screenshot to ingest"),
    app: str = Form(default=""),
    title: str = Form(default=""),
    store_frame: bool = Form(default=True),
) -> FrameIngestResponse:
    """Ingest an uploaded screenshot through the same pipeline as live capture.

    The frontend does not currently upload frames, but the README's chat UI and
    the demo tooling do, so this shares the exact capture path (privacy gate →
    caption → embed → store).
    """
    suffix = Path(file.filename or "frame.png").suffix.lower()
    if suffix not in IMAGE_SUFFIXES:
        raise HTTPException(status_code=415, detail=f"unsupported image type {suffix!r}")

    settings.frames_dir.mkdir(parents=True, exist_ok=True)
    target = settings.frames_dir / f"upload-{uuid.uuid4().hex}{suffix or '.png'}"
    try:
        with target.open("wb") as handle:
            shutil.copyfileobj(file.file, handle)
    finally:
        await file.close()

    previous_store = settings.capture_store_frames
    settings.capture_store_frames = bool(store_frame)
    try:
        result = await memory_service.ingest_frame(
            frame_path=target,
            app=app,
            title=title,
            phash="",
            force=False,
        )
    except RuntimeError as exc:
        logger.warning(
            "capture operation unavailable: %s",
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=503,
            detail="Screen capture is unavailable.",
        ) from exc
    finally:
        settings.capture_store_frames = previous_store

    return FrameIngestResponse(
        stored=bool(result.get("stored")),
        dropped=bool(result.get("dropped")),
        reason=result.get("reason"),
        app=str(result.get("app", "")),
        encrypted=bool(result.get("encrypted")),
        embed_mode=result.get("embed_mode"),
        vector_dim=(
            int(result["vector_dim"])
            if result.get("vector_dim") is not None
            else None
        ),
        entity_indexed=bool(
            result.get("entity_indexed")
        ),
        episode_updated=bool(
            result.get("episode_updated")
        ),
        episode_count=int(
            result.get("episode_count") or 0
        ),
        latency_ms=int(
            result.get("latency_ms") or 0
        ),
    )


