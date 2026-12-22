"""EchoMem backend — FastAPI application entry point.

Start it with::

    uvicorn main:app --reload --host 127.0.0.1 --port 8000     # from backend/
    python -m backend.main                                      # from repo root

Everything is local: Ollama (Qwen3.5 + nomic-embed-text), faster-whisper,
Kokoro TTS, LanceDB and SQLite. The process makes no outbound AI calls.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .api import (
    routes_assistant,
    routes_capture,
    routes_chat,
    routes_events,
    routes_health,
    routes_media,
    routes_memory,
    routes_preview,
    routes_provision,
    routes_settings,
)
from .core.config import settings
from .core.events import bus
from .core.logging_conf import log_with, setup_logging

logger = logging.getLogger("echomem")


def _require_storage_ready(
    repair_result: dict[str, int],
) -> None:
    """Block runtime startup while consistency repairs remain incomplete."""
    if (
        int(repair_result.get("failed_repairs", 0))
        or int(
            repair_result.get(
                "remaining_repairs",
                0,
            )
        )
    ):
        raise RuntimeError(
            "storage reconciliation is incomplete; "
            "capture startup is blocked"
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup: probe engines, start services. Shutdown: stop everything."""
    setup_logging(settings.log_level, settings.log_json)
    settings.ensure_dirs()

    from .capture.service import capture_service
    from .core.profile_manager import profile_manager
    from .models.ollama import ollama
    from .models.registry import registry
    from .services.assistant import assistant
    from .services.storage_repair import storage_reconciler
    from .storage.db import db

    log_with(logger, logging.INFO, "starting EchoMem backend", host=settings.host, port=settings.port)

    # Runtime settings changed through PUT /api/settings are stored in SQLite.
    # Restore them before profiles, assistants, or capture services start so a
    # persisted capture_enabled=false cannot fall back to the class default.
    restored = routes_settings.restore_persisted_settings()
    if restored:
        log_with(logger, logging.INFO, "restored runtime settings", settings=restored)

    repair_result = storage_reconciler.reconcile()
    logger.info(
        "storage reconciliation complete",
        extra={
            "echomem": {
                "discovered_sqlite_without_vector": (
                    repair_result[
                        "discovered_sqlite_without_vector"
                    ]
                ),
                "removed_vector_orphans": repair_result[
                    "removed_vector_orphans"
                ],
                "repaired_sqlite_rows": repair_result[
                    "repaired_sqlite_rows"
                ],
                "completed_vector_wipes": repair_result[
                    "completed_vector_wipes"
                ],
                "cleared_repairs": repair_result[
                    "cleared_repairs"
                ],
                "failed_repairs": repair_result[
                    "failed_repairs"
                ],
                "remaining_repairs": repair_result[
                    "remaining_repairs"
                ],
            }
        },
    )

    _require_storage_ready(repair_result)

    configured = str(db.get_setting("hardware_profile", settings.hardware_profile))
    decision = profile_manager.initialise(configured)
    await registry.apply_profile()
    logger.info("resource profile: %s", profile_manager.describe())
    health = await registry.refresh()
    for component, status in health.items():
        level = logging.INFO if status["available"] else logging.WARNING
        log_with(
            logger,
            level,
            f"engine {component}",
            engine=status["engine"],
            mode=status["mode"],
            detail=status["detail"],
        )

    if settings.offline_demo_mode:
        logger.warning(
            "OFFLINE DEMO MODE: labelled fallback engines permitted. "
            "Responses carry engine='fallback' — do not benchmark with this enabled."
        )

    if settings.memory_monitor_enabled:
        await profile_manager.start_monitor(settings.memory_monitor_interval_s)
    await assistant.start()

    if settings.capture_enabled:
        try:
            await capture_service.start()
        except Exception as exc:
            logger.warning("screen capture not started: %s", exc)

    app.state.ready = True
    yield

    # ------------------------------------------------------------- shutdown
    logger.info("shutting down")
    await capture_service.stop()
    await assistant.stop()
    await profile_manager.stop_monitor()
    await registry.unload_heavy()
    await ollama.aclose()
    app.state.ready = False


def create_app() -> FastAPI:
    app = FastAPI(
        title="EchoMem",
        description="Privacy-first, fully local memory assistant backend.",
        version="1.0.0",
        lifespan=lifespan,
        docs_url="/api/docs",
        redoc_url="/api/redoc",
        openapi_url="/api/openapi.json",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_origin_regex=r"^(https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?|tauri://localhost|http://tauri\.localhost)$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse(
            status_code=500,
            content={
                "detail": "An internal error occurred.",
                "request_path": request.url.path,
            },
        )

    @app.middleware("http")
    async def _log_requests(request: Request, call_next):
        started = asyncio.get_event_loop().time()
        response = await call_next(request)
        elapsed_ms = int((asyncio.get_event_loop().time() - started) * 1000)
        response.headers["X-Response-Time-MS"] = str(elapsed_ms)
        return response

    # ---------------------------------------------------------------- routes
    app.include_router(routes_health.router)
    app.include_router(routes_preview.router)
    app.include_router(routes_assistant.router)
    app.include_router(routes_chat.router)
    app.include_router(routes_memory.router)
    app.include_router(routes_capture.router)
    app.include_router(routes_media.router)
    app.include_router(routes_settings.router)
    app.include_router(routes_provision.router)
    app.include_router(routes_events.router)  # WebSocket /listen (no /api prefix)

    @app.get("/", include_in_schema=False)
    async def root() -> dict[str, Any]:
        return {
            "service": "echomem-backend",
            "version": "1.0.0",
            "docs": "/api/docs",
            "websocket": "ws://127.0.0.1:8000/listen",
            "local_only": True,
            "cloud_services": [],
        }

    return app


app = create_app()


if __name__ == "__main__":  # pragma: no cover
    import uvicorn

    uvicorn.run(
        "backend.main:app",
        host=settings.host,
        port=settings.port,
        reload=settings.reload,
        log_level=settings.log_level.lower(),
    )
