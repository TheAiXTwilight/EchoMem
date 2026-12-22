"""Assistant control endpoints (wake, speak, typed queries, status)."""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException

from ..services.assistant import assistant
from .schemas import SayRequest, TextQueryRequest, WakeRequest

logger = logging.getLogger("echomem.api.assistant")

router = APIRouter(prefix="/api/assistant", tags=["assistant"])


@router.get("/status")
async def status() -> dict[str, object]:
    """Current phase, loop liveness, mic/wake-word state."""
    return assistant.status()


@router.post("/wake")
async def wake(payload: WakeRequest | None = None) -> dict[str, object]:
    """Programmatic 'Hey Echo' — starts a listening cycle immediately."""
    result = assistant.trigger_wake()
    if not result.get("accepted"):
        raise HTTPException(status_code=409, detail=result)
    return {"detail": "wake queued", **result}


@router.post("/ask")
async def ask(payload: TextQueryRequest) -> dict[str, object]:
    """Queue a typed question; runs the full retrieve → answer → speak loop."""
    result = assistant.submit_text(payload.text)
    if not result.get("accepted"):
        raise HTTPException(status_code=409, detail=result)
    return {"detail": "query queued", "text": payload.text, **result}


@router.post("/say")
async def say(payload: SayRequest) -> dict[str, object]:
    """Speak text aloud right now (skips retrieval)."""
    if not payload.speak:
        return {"spoken": False, "text": payload.text}
    result = await assistant.say(payload.text)
    if not result.get("spoken"):
        raise HTTPException(status_code=409, detail=result)
    return {"detail": "spoken", "text": payload.text, **result}


