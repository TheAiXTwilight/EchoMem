"""Speech-to-text — faster-whisper (CTranslate2, INT8, CPU).

``base.en`` INT8 is ~142 MB and transcribes short utterances in well under a
second on a modern laptop CPU, which is what keeps the voice loop responsive
without a GPU.

The engine is imported lazily so the API server boots even when
``faster-whisper`` is not installed.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

import numpy as np

from ..core.config import settings
from .base import EngineUnavailable, have, lazy, run_blocking

logger = logging.getLogger("echomem.stt")


class WhisperSTT:
    """local faster-whisper wrapper with VAD-based filtering."""

    name = "faster-whisper"

    def __init__(
        self,
        model_size: str | None = None,
        device: str | None = None,
        compute_type: str | None = None,
    ) -> None:
        self.model_size = model_size or settings.stt_model
        self.device = device or settings.stt_device
        self.compute_type = compute_type or settings.stt_compute_type
        self._model: Any = None

    # --------------------------------------------------------------- loading
    def _load(self) -> Any:
        if self._model is not None:
            return self._model
        module = lazy("faster_whisper", "faster-whisper")
        logger.info(
            "loading faster-whisper",
            extra={"echomem": {"model": self.model_size, "compute": self.compute_type}},
        )
        started = time.perf_counter()
        self._model = module.WhisperModel(
            self.model_size,
            device=self.device,
            compute_type=self.compute_type,
        )
        logger.info("faster-whisper loaded in %.2fs", time.perf_counter() - started)
        return self._model

    def unload(self) -> None:
        self._model = None

    # --------------------------------------------------------------- probing
    async def available(self) -> tuple[bool, str]:
        """Lightweight installation probe; never load weights at startup."""
        if not have("faster_whisper"):
            return False, "python package 'faster-whisper' not installed"
        return True, (
            f"faster-whisper package installed; {self.model_size} will load lazily "
            f"({self.compute_type}, {self.device})"
        )

    def describe(self) -> dict[str, Any]:
        return {
            "engine": self.name,
            "model": self.model_size,
            "device": self.device,
            "compute_type": self.compute_type,
            "language": settings.stt_language,
            "loaded": self._model is not None,
        }

    # ----------------------------------------------------------- transcribing
    async def transcribe_array(
        self,
        audio: np.ndarray,
        sample_rate: int | None = None,
        language: str | None = None,
    ) -> dict[str, Any]:
        """Transcribe a mono float32 numpy array (16 kHz expected)."""
        model = await run_blocking(self._load)
        pcm = np.asarray(audio, dtype=np.float32).ravel()
        if pcm.size == 0:
            return {"text": "", "language": language or settings.stt_language, "duration_s": 0.0}

        def _run() -> Any:
            return model.transcribe(
                pcm,
                language=language or settings.stt_language,
                beam_size=1,
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 400},
                condition_on_previous_text=False,
            )

        started = time.perf_counter()
        segments_iter, info = await run_blocking(_run)
        segments = list(segments_iter)
        text = " ".join(segment.text.strip() for segment in segments).strip()

        avg_logprob = (
            sum(float(getattr(segment, "avg_logprob", -99.0)) for segment in segments)
            / len(segments)
            if segments
            else -99.0
        )
        no_speech_prob = (
            sum(float(getattr(segment, "no_speech_prob", 1.0)) for segment in segments)
            / len(segments)
            if segments
            else 1.0
        )
        compression_ratio = (
            max(float(getattr(segment, "compression_ratio", 0.0)) for segment in segments)
            if segments
            else 0.0
        )

        return {
            "text": text,
            "language": getattr(
                info,
                "language",
                language or settings.stt_language,
            ),
            "duration_s": float(
                getattr(
                    info,
                    "duration",
                    pcm.size / float(
                        sample_rate or settings.mic_sample_rate
                    ),
                )
            ),
            "latency_s": round(time.perf_counter() - started, 3),
            "segment_count": len(segments),
            "avg_logprob": round(avg_logprob, 4),
            "no_speech_prob": round(no_speech_prob, 4),
            "compression_ratio": round(compression_ratio, 4),
            "engine": self.name,
            "model": self.model_size,
        }

    async def transcribe_file(self, path: Path | str, language: str | None = None) -> dict[str, Any]:
        model = await run_blocking(self._load)

        def _run() -> Any:
            return model.transcribe(
                str(path),
                language=language or settings.stt_language,
                beam_size=1,
                vad_filter=True,
                condition_on_previous_text=False,
            )

        started = time.perf_counter()
        segments, info = await run_blocking(_run)
        text = " ".join(segment.text.strip() for segment in segments).strip()
        return {
            "text": text,
            "language": getattr(info, "language", language or settings.stt_language),
            "duration_s": float(getattr(info, "duration", 0.0)),
            "latency_s": round(time.perf_counter() - started, 3),
            "engine": self.name,
            "model": self.model_size,
        }


class NoAudioSTT:
    """Explicit stand-in used when no microphone / ASR is reachable."""

    name = "unavailable"

    async def available(self) -> tuple[bool, str]:
        return False, "no speech-to-text engine reachable (mic absent or faster-whisper missing)"

    def describe(self) -> dict[str, Any]:
        return {"engine": self.name, "reason": "no ASR backend"}

    async def transcribe_array(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        raise EngineUnavailable(self.name, "speech-to-text not available on this machine")

    async def transcribe_file(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        raise EngineUnavailable(self.name, "speech-to-text not available on this machine")


stt = WhisperSTT()




