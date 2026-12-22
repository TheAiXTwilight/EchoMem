"""Asynchronous event bus.

The bus is the single fan-out point between backend subsystems and every
connected overlay client (WebSocket ``/listen``). Producers publish plain
dictionaries; the WebSocket layer serialises them verbatim as JSON.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Dict, Set

logger = logging.getLogger("echomem.events")


class EventBus:
    """Broadcast-only pub/sub with per-subscriber queues."""

    def __init__(self, max_queue: int = 512) -> None:
        self._subscribers: Set[asyncio.Queue[Dict[str, Any]]] = set()
        self._max_queue = max_queue
        self._last_event: Dict[str, Any] | None = None
        self._lock = asyncio.Lock()

    async def publish(self, event: Dict[str, Any]) -> None:
        """Publish an event to every subscriber (never blocks the producer)."""
        self._last_event = event
        if not self._subscribers:
            return
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                try:
                    queue.get_nowait()  # drop the oldest to preserve liveness
                    queue.put_nowait(event)
                except (asyncio.QueueEmpty, asyncio.QueueFull):
                    pass

    def publish_nowait(self, event: Dict[str, Any]) -> None:
        """Synchronous publish for use from worker threads."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.call_soon_threadsafe(asyncio.create_task, self.publish(event))

    @asynccontextmanager
    async def subscribe(self) -> AsyncIterator[asyncio.Queue[Dict[str, Any]]]:
        queue: asyncio.Queue[Dict[str, Any]] = asyncio.Queue(maxsize=self._max_queue)
        async with self._lock:
            self._subscribers.add(queue)
        try:
            yield queue
        finally:
            async with self._lock:
                self._subscribers.discard(queue)

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    @property
    def last_event(self) -> Dict[str, Any] | None:
        return self._last_event


bus = EventBus()


# --------------------------------------------------------------------------
# Typed helpers for the overlay contract consumed by App.tsx
# --------------------------------------------------------------------------

PHASES = ("sleeping", "idle", "listening", "thinking", "speaking", "error")


async def emit_phase(phase: str) -> None:
    """Emit ``{"phase": ...}`` — the primary overlay state signal."""
    if phase not in PHASES:
        raise ValueError(f"unknown phase {phase!r}; expected one of {PHASES}")
    await bus.publish({"phase": phase})


async def emit_wake() -> None:
    """Emit ``{"type": "wake"}`` — reveals the orb and switches to listening."""
    await bus.publish({"type": "wake"})
    await bus.publish({"phase": "listening"})


async def emit_audio_level(level: float) -> None:
    """Emit ``{"type": "audio_level", "level": 0..1}`` for the orb amplitude."""
    await bus.publish({"type": "audio_level", "level": round(max(0.0, min(1.0, float(level))), 4)})


async def emit_ui_command(command: str) -> None:
    """Emit ``{"type": "ui_command", "command": "minimize"|"restore"|"hide"}``."""
    if command not in ("minimize", "restore", "hide"):
        raise ValueError(f"unknown ui command {command!r}")
    await bus.publish({"type": "ui_command", "command": command})


async def emit_notice(text: str, level: str = "info") -> None:
    """Emit a human-readable notice (overlay-safe: unknown types are ignored)."""
    await bus.publish({"type": "notice", "level": level, "text": text})


