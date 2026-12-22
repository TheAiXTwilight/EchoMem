"""WebSocket ``/listen`` — the overlay's single integration point.

Message contract (server → client), matching ``App.tsx`` exactly:

.. code-block:: json

    {"type": "wake"}                                  // reveal orb, go listening
    {"type": "wake_detected"}                         // alias, also accepted
    {"type": "ui_command", "command": "minimize"|"restore"|"hide"}
    {"type": "audio_level", "level": 0.0}             // 0..1, orb amplitude
    {"phase": "sleeping"|"idle"|"listening"|"thinking"|"speaking"|"error"}
    {"state": "..."}                                  // alias for "phase"

Forward-compatible extras the current UI safely ignores: ``hello``, ``notice``,
``transcript``, ``answer``, ``capture``.

Client → server messages are optional and never required for correct
operation. Supported: ``ping``, ``text_query``, ``wake``, ``ui_command``.
Unknown or malformed frames are ignored — the overlay must never be crashed by
a bad message (the frontend already guards ``JSON.parse`` the same way).
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ..core.events import bus, emit_phase, emit_ui_command, emit_wake
from ..services.assistant import assistant

logger = logging.getLogger("echomem.ws")

router = APIRouter(tags=["events"])


@router.websocket("/listen")
async def listen(websocket: WebSocket) -> None:
    """Stream the assistant timeline to the desktop overlay."""
    await websocket.accept()
    logger.info("overlay connected", extra={"echomem": {"client": websocket.client}})

    async with bus.subscribe() as queue:
        await _send(
            websocket,
            {
                "type": "hello",
                "phase": assistant.phase,
                "service": "echomem-backend",
                "version": "1.0.0",
            },
        )
        await _send(websocket, {"phase": assistant.phase})

        async def _pump() -> None:
            while True:
                event = await queue.get()
                await _send(websocket, event)

        pump = asyncio.create_task(_pump())
        try:
            while True:
                raw = await websocket.receive_text()
                await _handle_client_message(websocket, raw)
        except WebSocketDisconnect:
            logger.info("overlay disconnected")
        except Exception as exc:  # pragma: no cover - network dependent
            logger.debug("overlay socket error: %s", exc)
        finally:
            pump.cancel()
            try:
                await pump
            except (asyncio.CancelledError, Exception):
                pass


async def _send(websocket: WebSocket, payload: dict[str, Any]) -> None:
    try:
        await websocket.send_text(json.dumps(payload, default=str))
    except Exception:  # pragma: no cover - socket already closed
        pass


async def _handle_client_message(websocket: WebSocket, raw: str) -> None:
    if not raw or not raw.strip():
        return
    try:
        message = json.loads(raw)
    except (ValueError, TypeError):
        return
    if not isinstance(message, dict):
        return

    kind = str(message.get("type") or "").lower()
    if kind in ("ping", "heartbeat"):
        await _send(websocket, {"type": "pong", "phase": assistant.phase})
    elif kind in ("wake", "wake_now", "simulate_wake"):
        result = assistant.trigger_wake()
        if not result.get("accepted"):
            await _send(websocket, {"type": "notice", "level": "warn", "text": result.get("reason", "")})
    elif kind in ("text_query", "query", "ask"):
        text = str(message.get("text") or message.get("query") or "").strip()
        if text:
            result = assistant.submit_text(text)
            await _send(websocket, {"type": "query_queued", "accepted": bool(result.get("accepted"))})
    elif kind == "ui_command":
        command = str(message.get("command") or "")
        if command in ("minimize", "restore", "hide"):
            await emit_ui_command(command)
    elif kind == "phase":
        phase = str(message.get("phase") or message.get("state") or "")
        if phase in ("sleeping", "idle", "listening", "thinking", "speaking", "error"):
            await emit_phase(phase)


__all__ = ["router", "listen"]


