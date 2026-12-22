"""Wake-word detection using LiveKit WakeWord v2 streaming ONNX models.

EchoMem expects a classifier genuinely trained for ``Hey Echo`` at
``ECHOMEM_WAKEWORD_MODEL_PATH``. LiveKit WakeWord v2 models are stateful
streaming models and are incompatible with the deprecated v1/openWakeWord
classifier format.

The assistant currently supplies a recent microphone clip on each poll. To
avoid feeding overlapping audio repeatedly into a stateful stream, this wrapper
uses ``predict_clip`` when the v2 client provides it. ``predict_clip`` resets and
scores the complete clip safely. A small ``predict`` fallback remains only to
produce a clear result with compatible clients; it is not a substitute for a
properly trained v2 model.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any, Mapping

import numpy as np

from ..core.config import settings
from .base import EngineUnavailable, lazy

logger = logging.getLogger("echomem.wakeword")

MIN_CLIP_SAMPLES = 1600  # 100 ms at 16 kHz; normal polls provide about 2 s.
MAX_CLIP_SAMPLES = 48000  # Cap clip scoring at 3 s to bound inference work.


class WakeWord:
    """Load and score one LiveKit WakeWord v2 model."""

    name = "livekit-wakeword-v2"

    def __init__(self, model_path: str | None = None, threshold: float | None = None) -> None:
        self.model_path = Path(model_path or settings.wakeword_model_path)
        self.threshold = float(threshold if threshold is not None else settings.wakeword_threshold)
        self._model: Any = None
        self._lock = threading.Lock()
        self._phrase = self.model_path.stem or "hey_echo"

    # --------------------------------------------------------------- loading
    def _load(self) -> Any:
        with self._lock:
            if self._model is not None:
                return self._model
            if not self.model_path.exists():
                raise EngineUnavailable(
                    self.name,
                    f"wake-word model missing: {self.model_path}",
                    hint=(
                        "train 'hey echo' with LiveKit WakeWord v2, copy the exported "
                        "ONNX file here, or set ECHOMEM_WAKEWORD_MODEL_PATH"
                    ),
                )
            module = lazy("livekit.wakeword", "livekit-wakeword>=2.0.0,<3.0.0")
            try:
                self._model = module.WakeWordModel(
                    models=[str(self.model_path)],
                    sample_rate=int(settings.mic_sample_rate),
                )
            except TypeError:
                # Some v2 client builds infer 16 kHz and do not expose sample_rate.
                self._model = module.WakeWordModel(models=[str(self.model_path)])
            except Exception as exc:
                raise EngineUnavailable(
                    self.name,
                    f"could not load v2 wake-word model: {exc}",
                    hint="retrain the phrase with the current LiveKit WakeWord v2 CLI",
                ) from exc
            logger.info(
                "wake-word model loaded",
                extra={"echomem": {"path": str(self.model_path), "format": "livekit-v2-streaming"}},
            )
            return self._model

    # --------------------------------------------------------------- probing
    async def available(self) -> tuple[bool, str]:
        # Persisted settings are restored after module-level construction.
        self.threshold = float(settings.wakeword_threshold)
        if not self.model_path.exists():
            return False, f"model file missing: {self.model_path}"
        try:
            model = self._load()
            required_methods = (
                "predict",
                "predict_clip",
                "reset",
            )
            missing = [
                method
                for method in required_methods
                if not callable(getattr(model, method, None))
            ]
            if missing:
                return False, (
                    "incompatible LiveKit WakeWord runtime; "
                    "missing v2 methods: "
                    + ", ".join(missing)
                )
        except EngineUnavailable as exc:
            return False, str(exc)
        except Exception as exc:
            return False, f"load failed: {exc}"
        return True, (
            f"{self.name} phrase={self._phrase} threshold={self.threshold} "
            f"model={self.model_path.name}"
        )

    def describe(self) -> dict[str, Any]:
        return {
            "engine": self.name,
            "format": "livekit-v2-streaming-onnx",
            "phrase": self._phrase,
            "model_path": str(self.model_path),
            "model_present": self.model_path.exists(),
            "threshold": self.threshold,
            "enabled": settings.wakeword_enabled,
            "sample_rate": int(settings.mic_sample_rate),
        }

    # -------------------------------------------------------------- detection
    def detect(self, clip: np.ndarray) -> tuple[bool, float]:
        """Score a recent mono clip and return ``(fired, confidence)``.

        The assistant polls with overlapping audio. LiveKit v2 ``predict_clip``
        is therefore preferred because it handles a whole clip independently.
        The model is reset after a fired detection to prevent stale streaming
        state from immediately retriggering.
        """
        # Honour persisted/runtime threshold updates.
        self.threshold = float(settings.wakeword_threshold)
        model = self._load()
        pcm = np.asarray(clip, dtype=np.float32).reshape(-1)
        if pcm.size < MIN_CLIP_SAMPLES:
            return False, 0.0
        if pcm.size > MAX_CLIP_SAMPLES:
            pcm = pcm[-MAX_CLIP_SAMPLES:]
        if not np.all(np.isfinite(pcm)):
            pcm = np.nan_to_num(pcm, nan=0.0, posinf=1.0, neginf=-1.0)
        pcm = np.clip(pcm, -1.0, 1.0).astype(np.float32, copy=False)

        with self._lock:
            predict_clip = getattr(model, "predict_clip", None)
            if callable(predict_clip):
                raw_scores = predict_clip(pcm)
            else:
                # Compatibility fallback. A genuine v2 client should normally
                # expose predict_clip; predict() remains valid streaming API.
                reset = getattr(model, "reset", None)
                if callable(reset):
                    reset()
                raw_scores = model.predict(pcm)

            best = _best_score(raw_scores, preferred_key=self._phrase)
            fired = best >= self.threshold
            if fired:
                reset = getattr(model, "reset", None)
                if callable(reset):
                    reset()
        return fired, best

    def reset(self) -> None:
        """Clear streaming state after lifecycle transitions."""
        model = self._model
        reset = getattr(model, "reset", None) if model is not None else None
        if callable(reset):
            with self._lock:
                reset()

    @property
    def phrase(self) -> str:
        return self._phrase


class NoWakeWord:
    """Explicit stand-in when no wake-word model is deployed."""

    name = "unavailable"

    async def available(self) -> tuple[bool, str]:
        return False, "no wake-word model deployed"

    def describe(self) -> dict[str, Any]:
        return {"engine": self.name, "reason": "no wake-word model"}

    def detect(self, window: Any) -> tuple[bool, float]:
        return False, 0.0

    def reset(self) -> None:
        return None


def _best_score(raw_scores: Any, *, preferred_key: str) -> float:
    """Normalise LiveKit client score shapes to one finite confidence value."""
    values: list[float] = []
    if isinstance(raw_scores, Mapping):
        preferred = raw_scores.get(preferred_key)
        if preferred is not None:
            values.append(_as_score(preferred))
        values.extend(_as_score(value) for value in raw_scores.values())
    elif isinstance(raw_scores, (list, tuple, np.ndarray)):
        values.extend(_as_score(value) for value in np.asarray(raw_scores).reshape(-1))
    elif raw_scores is not None:
        values.append(_as_score(raw_scores))
    finite = [value for value in values if np.isfinite(value)]
    return float(max(finite, default=0.0))


def _as_score(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


wakeword = WakeWord()
