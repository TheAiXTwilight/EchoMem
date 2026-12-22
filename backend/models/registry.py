"""Engine registry — resolves every AI subsystem with an explicit fallback policy.

Resolution rules (deliberately conservative):

1. Probe the **real** engine (Ollama / faster-whisper / Kokoro / livekit-wakeword).
2. If it answers, use it.
3. If it does not and ``ECHOMEM_OFFLINE_DEMO_MODE`` is **false** (the default),
   the engine resolves to ``None`` — callers then fail loudly with HTTP 503
   rather than returning a fake answer.
4. If demo mode is **true**, substitute the labelled fallback engine
   (hashing embedder / extractive responder / tone voice) so the pipeline can
   be demonstrated without model weights.

Nothing here ever routes to a remote inference service.
"""

from __future__ import annotations

import logging
from typing import Any, Sequence

from ..core.config import settings
from .embed import Embedder, HashingEmbedder, embedder, hash_embedder
from .fallback import FallbackResponder, fallback_responder
from .ocr import ocr
from .stt import WhisperSTT, stt
from .tts import KokoroTTS, PiperTTS, ToneTTS, piper_tts, tone_tts, tts
from .vlm import VLM, vlm
from .wakeword import NoWakeWord, WakeWord, wakeword

logger = logging.getLogger("echomem.registry")

FALLBACKS: dict[str, Any] = {
    "vlm": fallback_responder,
    "embed": hash_embedder,
    "tts": tone_tts,
}

PRIMARY: dict[str, Any] = {
    "vlm": vlm,
    "embed": embedder,
    "ocr": ocr,
    "stt": stt,
    "tts": tts,
    "wakeword": wakeword,
}

LABELS = {
    "vlm": "Qwen3.5 chat + vision (Ollama)",
    "embed": "nomic-embed-text v1.5 (Ollama)",
    "ocr": "RapidOCR ONNX Runtime",
    "stt": "faster-whisper INT8",
    "tts": "Kokoro-82M TTS",
    "wakeword": "livekit-wakeword (Hey Echo)",
}


class Registry:
    """Holds resolved engines plus the last availability probe result."""

    def __init__(self) -> None:
        self.engines: dict[str, Any] = {}
        self.health: dict[str, dict[str, Any]] = {}
        self.refreshed_at: float = 0.0

    # ---------------------------------------------------------------- probing
    async def refresh(self) -> dict[str, dict[str, Any]]:
        """Probe every subsystem and (re)resolve engines."""
        import time

        for key, engine in PRIMARY.items():
            status = await self._probe(key, engine)
            self.health[key] = status
            self.engines[key] = status["engine_object"]
            logger.info(
                "engine resolved",
                extra={"echomem": {"component": key, "engine": status["engine"], "ok": status["available"]}},
            )
        self.refreshed_at = time.time()
        for key, status in self.health.items():
            status.pop("engine_object", None)
        return self.health

    async def _probe(self, key: str, engine: Any) -> dict[str, Any]:
        try:
            ok, detail = await engine.available()
        except Exception as exc:  # pragma: no cover - defensive
            ok, detail = False, f"probe raised {type(exc).__name__}: {exc}"

        record: dict[str, Any] = {
            "component": key,
            "label": LABELS.get(key, key),
            "primary_engine": getattr(engine, "name", key),
            "primary_available": bool(ok),
            "detail": detail,
            "demo_mode": settings.offline_demo_mode,
        }

        if ok:
            record.update({"available": True, "engine": getattr(engine, "name", key), "mode": "primary"})
            record["engine_object"] = engine
            return record

        fallback = FALLBACKS.get(key)
        if settings.offline_demo_mode and fallback is not None:
            record.update(
                {
                    "available": True,
                    "engine": getattr(fallback, "name", "fallback"),
                    "mode": "fallback",
                    "warning": "offline demo mode: real model not present, labelled fallback in use",
                }
            )
            record["engine_object"] = fallback
            return record

        record.update(
            {
                "available": False,
                "engine": None,
                "mode": "unavailable",
                "warning": "real engine not available; set ECHOMEM_OFFLINE_DEMO_MODE=true to allow fallback",
            }
        )
        record["engine_object"] = None
        return record

    async def apply_profile(self) -> None:
        """Point configurable wrappers at the effective profile models."""
        from ..core.profile_manager import profile_manager
        config = profile_manager.config
        vlm.model = config.vlm_model
        stt.model_size = config.stt_model
        selected_tts = {"piper": piper_tts, "kokoro": tts}.get(config.tts_engine)
        if selected_tts is None:
            PRIMARY.pop("tts", None)
            self.engines["tts"] = None
            self.health["tts"] = {
                "component": "tts", "label": "TTS disabled by resource state",
                "available": False, "engine": None, "mode": "disabled",
                "detail": "disabled by effective profile/runtime state",
            }
        else:
            PRIMARY["tts"] = selected_tts
            LABELS["tts"] = "Piper TTS" if selected_tts is piper_tts else "Kokoro-82M TTS"

    async def runtime_status(self) -> dict[str, Any]:
        """Report installation separately from current model residency."""
        from .ollama import ollama

        running = await ollama.running()
        return {
            "in_process": {
                "ocr": bool(getattr(ocr, "_engine", None)),
                "stt": bool(getattr(stt, "_model", None)),
                "tts": bool(getattr(tts, "_kokoro", None)),
            },
            "ollama": [
                {
                    "name": item.get("name") or item.get("model"),
                    "size": item.get("size"),
                    "size_vram": item.get("size_vram"),
                    "expires_at": item.get("expires_at"),
                }
                for item in running
            ],
        }

    async def relieve_active_pressure(self) -> dict[str, Any]:
        """Release optional active-session resources without unloading STT/TTS.

        Qwen is deliberately not interrupted here because it may be generating
        an answer. The assistant explicitly unloads Qwen before TTS. Full
        cleanup remains the responsibility of unload_heavy() at session expiry.
        """
        import gc

        before = await self.runtime_status()

        unload_ocr = getattr(ocr, "unload", None)
        if unload_ocr:
            result = unload_ocr()
            if hasattr(result, "__await__"):
                await result

        from .ollama import ollama

        embed_unloaded = await ollama.unload(embedder.model)
        gc.collect()

        after = await self.runtime_status()
        return {
            "before": before,
            "after": after,
            "embedding_unload_requested": embed_unloaded,
        }

    async def unload_heavy(self) -> dict[str, Any]:
        """Release local sessions and evict both Ollama models.

        Returns before/after residency so callers and verification can prove
        that cleanup occurred. Installed model files are never removed.
        """
        import gc

        before = await self.runtime_status()
        for engine in (stt, tts, piper_tts, ocr):
            unload = getattr(engine, "unload", None)
            if unload:
                result = unload()
                if hasattr(result, "__await__"):
                    await result

        from .ollama import ollama
        requested = {
            vlm.model: await ollama.unload(vlm.model),
            embedder.model: await ollama.unload(embedder.model),
        }
        gc.collect()
        after = await self.runtime_status()
        return {"before": before, "after": after, "ollama_unload_requested": requested}

    # ---------------------------------------------------------------- access
    def get(self, key: str) -> Any:
        """Return the resolved engine or ``None`` (never raises)."""
        return self.engines.get(key)

    def require(self, key: str) -> Any:
        """Return the resolved engine or raise :class:`RuntimeError` (→ HTTP 503)."""
        engine = self.get(key)
        if engine is None:
            status = self.health.get(key, {})
            raise RuntimeError(
                f"{LABELS.get(key, key)} is not available: {status.get('detail', 'unknown')}. "
                f"{status.get('warning', '')}".strip()
            )
        return engine

    def mode(self, key: str) -> str:
        return str(self.health.get(key, {}).get("mode", "unknown"))

    def is_fallback(self, key: str) -> bool:
        return self.mode(key) == "fallback"

    # --------------------------------------------------------------- reports
    def describe(self) -> dict[str, Any]:
        from ..core.profile_manager import profile_manager
        profile = profile_manager.config
        components = {name: dict(status) for name, status in self.health.items()}
        loaded = {
            "ocr": bool(getattr(ocr, "_engine", None)),
            "stt": bool(getattr(stt, "_model", None)),
            "tts": bool(getattr(tts, "_kokoro", None)),
        }
        for name, status in components.items():
            status["installed"] = bool(status.get("primary_available"))
            status["enabled"] = status.get("mode") != "disabled"
            if name in loaded:
                status["loaded"] = loaded[name]
        return {
            "demo_mode": settings.offline_demo_mode,
            "refreshed_at": self.refreshed_at,
            "components": components,
            "stack": {
                "profile": profile.name.value,
                "runtime_state": profile_manager.state.value,
                "chat_model": vlm.model,
                "vision_model": vlm.model,
                "embed_model": embedder.model,
                "stt_model": stt.model_size,
                "tts_engine": profile.tts_engine,
                "tts_voice": settings.tts_voice,
                "wakeword_model": settings.wakeword_model_path,
                "ollama_host": settings.ollama_host,
            },
            "cloud_services": [],
        }

    async def embed_texts(self, texts: Sequence[str]) -> tuple[list[list[float]], str]:
        engine = self.require("embed")
        vectors = await engine.embed_many(list(texts))
        return vectors, self.mode("embed")

    async def embed_one(self, text: str) -> tuple[list[float], str]:
        vectors, mode = await self.embed_texts([text])
        return vectors[0], mode


registry = Registry()
