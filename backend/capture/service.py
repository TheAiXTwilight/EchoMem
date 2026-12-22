"""Background screen-capture loop.

Runs as an ``asyncio`` task inside the FastAPI process. Each tick grabs a frame,
compares its pHash against the previous stored frame, and only then pays for a
VLM caption plus an embedding. That change-detection gate is what keeps CPU and
disk sane on a laptop: an idle desktop produces zero memories.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from ..core.config import settings
from ..core.events import bus
from ..services.memory import memory_service
from .phash import changed
from .screen import screen

logger = logging.getLogger("echomem.capture")


class CaptureService:
    """Always-on (but pausable) screen memory recorder."""

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._running = False
        self._last_phash: str | None = None
        self._ticks = 0
        self._stored = 0
        self._dropped = 0
        self._skipped = 0
        self._errors = 0
        self._last_tick_at: float | None = None
        self._last_result: dict[str, Any] | None = None
        self._paused = False

    # ------------------------------------------------------------- lifecycle
    @property
    def running(self) -> bool:
        return self._running

    @property
    def paused(self) -> bool:
        return self._paused

    async def start(self) -> dict[str, Any]:
        if self._running:
            return self.status()
        ok, detail = await asyncio.get_running_loop().run_in_executor(None, screen.available)
        if not ok:
            raise RuntimeError(f"screen capture unavailable: {detail}")
        self._running = True
        self._task = asyncio.create_task(self._loop(), name="echomem-capture")
        logger.info("capture loop started", extra={"echomem": {"interval": settings.capture_interval_s}})
        return self.status()

    async def stop(self) -> dict[str, Any]:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
        logger.info("capture loop stopped")
        return self.status()

    async def set_paused(self, paused: bool) -> dict[str, Any]:
        self._paused = bool(paused)
        return self.status()

    def status(self) -> dict[str, Any]:
        from ..core.profile_manager import profile_manager
        return {
            "enabled": settings.capture_enabled,
            "running": self._running,
            "paused": self._paused,
            "interval_s": profile_manager.config.capture_interval_s,
            "phash_threshold": settings.capture_phash_distance,
            "ticks": self._ticks,
            "stored": self._stored,
            "dropped": self._dropped,
            "skipped_unchanged": self._skipped,
            "errors": self._errors,
            "last_tick_at": self._last_tick_at,
            "last_result": _safe_capture_result(
                self._last_result
            ),
            "screen": screen.describe(),
        }

    # ----------------------------------------------------------------- loop
    async def _loop(self) -> None:
        while self._running:
            try:
                if not self._paused:
                    await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._errors += 1
                logger.error("capture tick failed: %s", exc)
            from ..core.profile_manager import profile_manager
            await asyncio.sleep(max(0.25, float(profile_manager.config.capture_interval_s)))

    async def tick(self, force: bool = False) -> dict[str, Any]:
        """Run one capture cycle (also exposed as ``POST /api/capture/tick``)."""
        loop = asyncio.get_running_loop()
        frame = await loop.run_in_executor(None, screen.grab)
        self._ticks += 1
        self._last_tick_at = time.time()

        if frame is None:
            self._errors += 1
            return {"stored": False, "reason": "no frame captured"}

        if not force and not changed(self._last_phash, frame.phash):
            self._skipped += 1
            self._last_result = {
                "stored": False,
                "dropped": False,
                "reason": "unchanged",
            }
            frame.image.close()
            _discard(frame.path)
            return dict(self._last_result)

        self._last_phash = frame.phash
        try:
            result = await memory_service.ingest_frame(
                frame_path=frame.path,
                app=frame.app,
                title=frame.title,
                phash=frame.phash,
                image=frame.image,
            )
        finally:
            try:
                frame.image.close()
            except Exception:
                pass

        if result.get("stored"):
            self._stored += 1
        else:
            self._dropped += 1

        result["app"] = frame.app
        public_result = _safe_capture_result(result) or {
            "stored": False,
            "dropped": True,
            "reason": "capture result unavailable",
        }
        self._last_result = public_result
        await bus.publish(
            {
                "type": "capture",
                "stored": bool(result.get("stored")),
                "app": frame.app,
            }
        )
        logger.info(
            "capture tick",
            extra={
                "echomem": {
                    "stored": result.get("stored"),
                    "app": frame.app,
                    "ms": result.get("latency_ms"),
                }
            },
        )
        return dict(public_result)


def _safe_capture_result(
    result: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Expose operational status without captured content or internals."""
    if result is None:
        return None

    allowed = (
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
    )
    return {
        key: result.get(key)
        for key in allowed
        if key in result
    }


def _discard(path: Any) -> None:
    try:
        from pathlib import Path

        Path(path).unlink(missing_ok=True)
    except Exception:
        pass


capture_service = CaptureService()


