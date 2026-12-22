"""Health, model status and diagnostics endpoints."""

from __future__ import annotations

import logging
import platform
import time
from typing import Any

from fastapi import APIRouter, Response

from ..audio.mic import mic
from ..audio.player import player
from ..capture.screen import screen
from ..core.config import settings
from ..models.ollama import ollama
from ..models.registry import registry
from ..privacy.gate import gate
from ..storage.db import db
from ..storage.vector import store
from .schemas import StatusEnvelope

logger = logging.getLogger("echomem.api.health")

router = APIRouter(prefix="/api", tags=["health"])

_STARTED = time.time()


@router.get("/health", response_model=StatusEnvelope)
async def health() -> StatusEnvelope:
    """Liveness probe. Always 200 once the event loop is up."""
    return StatusEnvelope()


@router.get("/status")
async def status() -> dict[str, Any]:
    """Aggregated status — everything the settings screen needs in one call."""
    components = registry.health
    ready = all(item.get("available") for item in components.values()) if components else False
    degraded = any(item.get("mode") == "fallback" for item in components.values())
    ok, ollama_detail = await ollama.ping()
    return {
        "ok": True,
        "service": "echomem-backend",
        "version": "1.0.0",
        "uptime_s": round(time.time() - _STARTED, 1),
        "ready": ready,
        "degraded": degraded,
        "demo_mode": settings.offline_demo_mode,
        "assistant": assistant_status(),
        "capture": capture_status(),
        "ollama": {"host": settings.ollama_host, "reachable": ok, "detail": ollama_detail},
        "models": registry.describe(),
        "storage": {
            "sqlite": {
                "backend": "sqlite",
                "memories": db.count_memories(),
            },
            "lancedb": store.health(),
        },
        "privacy": gate.describe(),
        "audio": {"mic": mic.describe(), "player": player.describe()},
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "python": platform.python_version(),
            "machine": platform.machine(),
        },
    }


@router.get("/models/status")
async def models_status(refresh: bool = False) -> dict[str, Any]:
    """Per-engine installation and policy status.

    Pass ``?refresh=true`` to re-probe. Heavy engines remain lazy and are not
    loaded merely to answer this request.
    """
    if refresh or not registry.health:
        await registry.refresh()
    return registry.describe()


@router.get("/models/runtime")
async def models_runtime() -> dict[str, Any]:
    """Current in-process and Ollama model residency."""
    return await registry.runtime_status()


@router.post("/models/unload")
async def models_unload() -> dict[str, Any]:
    """Release heavy model sessions without deleting installed artifacts."""
    result = await registry.unload_heavy()
    db.log_event("models_unloaded", str(result.get("before", {})))
    return {"unloaded": True, **result}


@router.get("/system")
async def system() -> dict[str, Any]:
    """Diagnostics: paths, effective config, screen/mic availability."""
    return {
        "settings": {
            "host": settings.host,
            "port": settings.port,
            "ollama_host": settings.ollama_host,
            "chat_model": settings.chat_model,
            "embed_model": settings.embed_model,
            "embed_dim": settings.embed_dim,
            "stt_model": settings.stt_model,
            "tts_voice": settings.tts_voice,
            "capture_enabled": settings.capture_enabled,
            "capture_interval_s": settings.capture_interval_s,
            "offline_demo_mode": settings.offline_demo_mode,
            "vault_required": settings.vault_required,
        },
        "paths": {
            "data_dir": str(settings.data_dir),
            "db_dir": str(settings.db_dir),
            "frames_dir": str(settings.frames_dir),
            "models_dir": str(settings.models_dir),
        },
        "screen": screen.describe(),
        "mic": mic.describe(),
        "player": player.describe(),
    }


@router.get("/events")
async def recent_events(limit: int = 50) -> dict[str, Any]:
    """Recent internal events (captures, drops, deletes)."""
    return {"events": db.recent_events(limit=limit)}


@router.get("/metrics", response_class=Response)
async def metrics() -> Response:
    """Minimal Prometheus-style text exposition."""
    from ..capture.service import capture_service
    from ..services.assistant import assistant

    stats = db.stats()
    lines = [
        "# HELP echomem_memories_total Stored screen memories",
        "# TYPE echomem_memories_total counter",
        f"echomem_memories_total {stats.get('stored') or 0}",
        "# HELP echomem_memories_dropped Frames dropped by the privacy gate",
        "# TYPE echomem_memories_dropped counter",
        f"echomem_memories_dropped {stats.get('dropped') or 0}",
        "# HELP echomem_vector_rows Rows in the LanceDB index",
        "# TYPE echomem_vector_rows gauge",
        f"echomem_vector_rows {store.count()}",
        "# HELP echomem_capture_ticks Capture loop iterations",
        "# TYPE echomem_capture_ticks counter",
        f"echomem_capture_ticks {capture_service._ticks}",
        "# HELP echomem_interactions Assistant interactions",
        "# TYPE echomem_interactions counter",
        f"echomem_interactions {assistant.interactions}",
        "# HELP echomem_uptime_seconds Process uptime",
        "# TYPE echomem_uptime_seconds gauge",
        f"echomem_uptime_seconds {round(time.time() - _STARTED, 1)}",
    ]
    return Response(content="\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")


def assistant_status() -> dict[str, Any]:  # pragma: no cover - thin delegate
    from ..services.assistant import assistant

    return assistant.status()


def capture_status() -> dict[str, Any]:  # pragma: no cover - thin delegate
    from ..capture.service import capture_service

    return capture_service.status()
