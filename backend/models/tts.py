"""Text-to-speech — Kokoro-82M (pykokoro / kokoro-onnx, Apache-2.0, CPU).

54 voices, 24 kHz output, roughly 6x real-time on a laptop CPU. Beyond
synthesising the waveform, this module computes a normalised RMS envelope that
the assistant loop streams to the overlay as ``audio_level`` events so the orb
reacts to the actual speech it is producing.
"""

from __future__ import annotations

import logging
import struct
import wave
from pathlib import Path
from typing import Any

import numpy as np

from ..core.config import settings
from .base import EngineUnavailable, have, lazy, run_blocking

logger = logging.getLogger("echomem.tts")

VOICES = [
    "af_heart", "af_alloy", "af_aoede", "af_bella", "af_jessica", "af_kore",
    "af_nicole", "af_nova", "af_river", "af_sarah", "af_sky",
    "am_adam", "am_echo", "am_eric", "am_fenrir", "am_liam", "am_michael",
    "am_onyx", "am_puck", "am_santa",
    "bf_emma", "bf_isabella", "bm_george", "bm_lewis",
]


class KokoroTTS:
    """Kokoro-82M inference through the ONNX runtime (pykokoro/kokoro-onnx)."""

    name = "kokoro-82m"

    def __init__(
        self,
        model_path: str | None = None,
        voices_path: str | None = None,
        voice: str | None = None,
    ) -> None:
        self.model_path = Path(model_path or settings.tts_model_path)
        self.voices_path = Path(voices_path or settings.tts_voices_path)
        self.voice = voice or settings.tts_voice
        self._kokoro: Any = None

    # --------------------------------------------------------------- loading
    def _load(self) -> Any:
        if self._kokoro is not None:
            return self._kokoro
        if not self.model_path.exists():
            raise EngineUnavailable(
                self.name,
                f"model file missing: {self.model_path}",
                hint="bash scripts/pull_models.sh",
            )
        module = None
        for candidate in ("kokoro_onnx", "pykokoro"):
            try:
                module = lazy(candidate, candidate)
                break
            except EngineUnavailable:
                continue
        if module is None:  # pragma: no cover
            raise EngineUnavailable(self.name, "install kokoro-onnx (or pykokoro)")
        if hasattr(module, "Kokoro"):
            self._kokoro = module.Kokoro(str(self.model_path), str(self.voices_path))
        else:  # pykokoro exposes a create()/KokoroPipeline style API
            self._kokoro = module
        logger.info("kokoro loaded", extra={"echomem": {"voice": self.voice}})
        return self._kokoro

    async def available(self) -> tuple[bool, str]:
        """Check files/package without allocating the ONNX model."""
        if not self.model_path.exists():
            return False, f"kokoro model missing at {self.model_path}"
        if not self.voices_path.exists():
            return False, f"kokoro voices missing at {self.voices_path}"
        if not (have("kokoro_onnx") or have("pykokoro")):
            return False, "install kokoro-onnx (or pykokoro)"
        return True, f"kokoro-82m installed; voice={self.voice}; loads lazily"

    def unload(self) -> None:
        self._kokoro = None

    def describe(self) -> dict[str, Any]:
        return {
            "engine": self.name,
            "voice": self.voice,
            "speed": settings.tts_speed,
            "sample_rate": settings.tts_sample_rate,
            "model_path": str(self.model_path),
            "model_present": self.model_path.exists(),
            "loaded": self._kokoro is not None,
            "voices": VOICES,
            "license": "Apache-2.0",
        }

    # ---------------------------------------------------------- synthesising
    async def synth(
        self,
        text: str,
        voice: str | None = None,
        speed: float | None = None,
        out_path: Path | None = None,
    ) -> dict[str, Any]:
        """Synthesise ``text`` to a WAV file and return metadata + envelope."""
        engine = await run_blocking(self._load)
        text = (text or "").strip()
        if not text:
            raise ValueError("cannot synthesise empty text")

        def _run() -> tuple[np.ndarray, int]:
            if hasattr(engine, "create"):
                stream = engine.create(text, voice=voice or self.voice, speed=speed or settings.tts_speed)
                samples, rate = _from_stream(stream)
            else:
                samples, rate = engine.create(
                    text, voice=voice or self.voice, speed=speed or settings.tts_speed, lang="en-us"
                )
            return np.asarray(samples, dtype=np.float32), int(rate or settings.tts_sample_rate)

        samples, rate = await run_blocking(_run)
        out_path = out_path or (settings.audio_dir / f"tts-{int(_now_ms())}.wav")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        write_wav(out_path, samples, rate)
        return {
            "engine": self.name,
            "voice": voice or self.voice,
            "sample_rate": rate,
            "duration_s": round(len(samples) / float(rate), 3),
            "path": str(out_path),
            "envelope": rms_envelope(samples, rate),
        }


class PiperTTS:
    """Very small production TTS fallback using the local Piper executable."""

    name = "piper"

    def __init__(self) -> None:
        self.model_path = Path(settings.piper_model_path)

    async def available(self) -> tuple[bool, str]:
        import shutil
        executable = shutil.which(settings.piper_executable)
        if not executable:
            return False, "piper executable not installed"
        if not self.model_path.exists():
            return False, f"piper voice missing at {self.model_path}"
        return True, f"piper voice={self.model_path.stem}"

    def unload(self) -> None:
        return None

    async def synth(self, text: str, voice: str | None = None, speed: float | None = None,
                    out_path: Path | None = None) -> dict[str, Any]:
        import asyncio
        out_path = out_path or (settings.audio_dir / f"tts-piper-{int(_now_ms())}.wav")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        process = await asyncio.create_subprocess_exec(
            settings.piper_executable, "--model", str(self.model_path), "--output_file", str(out_path),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, error = await process.communicate((text.strip() + "\n").encode())
        if process.returncode:
            raise EngineUnavailable(self.name, error.decode(errors="replace")[:300])
        with wave.open(str(out_path), "rb") as handle:
            rate = handle.getframerate()
            frames = handle.getnframes()
            pcm = np.frombuffer(handle.readframes(frames), dtype="<i2").astype(np.float32) / 32767.0
        return {"engine": self.name, "voice": self.model_path.stem, "sample_rate": rate,
                "duration_s": round(len(pcm) / float(rate), 3), "path": str(out_path),
                "envelope": rms_envelope(pcm, rate)}


class ToneTTS:
    """Deterministic offline fallback voice (offline demo mode only).

    Renders a real, playable WAV whose amplitude envelope follows the sentence
    structure of the text. It is not a neural voice — it exists so that the
    TTS → audio-level → overlay path can be demonstrated and tested on a
    machine without the Kokoro weights. Always tagged ``engine="tone-fallback"``.
    """

    name = "tone-fallback"

    def __init__(self, voice: str | None = None) -> None:
        self.voice = voice or settings.tts_voice

    async def available(self) -> tuple[bool, str]:
        return True, "always available (synthetic envelope, no model required)"

    def describe(self) -> dict[str, Any]:
        return {"engine": self.name, "note": "offline demo fallback, not a neural voice"}

    async def synth(
        self,
        text: str,
        voice: str | None = None,
        speed: float | None = None,
        out_path: Path | None = None,
    ) -> dict[str, Any]:
        rate = settings.tts_sample_rate
        words = max(1, len((text or "").split()))
        duration = min(12.0, words * 0.34 / float(speed or settings.tts_speed))
        total = int(duration * rate)
        t = np.linspace(0, duration, total, dtype=np.float32)
        carrier = (
            0.42 * np.sin(2 * np.pi * 172.0 * t)
            + 0.26 * np.sin(2 * np.pi * 258.0 * t)
            + 0.12 * np.sin(2 * np.pi * 341.0 * t)
        )
        # Syllable-rate amplitude modulation + phrase pauses at punctuation.
        syllable = 0.55 + 0.45 * np.sin(2 * np.pi * 4.1 * t)
        envelope = np.clip(syllable, 0.0, 1.0)
        for index, char in enumerate(text or ""):
            if char in ".!?":
                start = int((index + 1) / max(1, len(text)) * total)
                envelope[start : start + int(0.12 * rate)] *= 0.05
        fade = int(0.03 * rate)
        if fade > 0:
            envelope[:fade] *= np.linspace(0, 1, fade)
            envelope[-fade:] *= np.linspace(1, 0, fade)
        samples = (carrier * envelope * 0.6).astype(np.float32)

        out_path = out_path or (settings.audio_dir / f"tts-fallback-{int(_now_ms())}.wav")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        write_wav(out_path, samples, rate)
        return {
            "engine": self.name,
            "voice": voice or self.voice,
            "sample_rate": rate,
            "duration_s": round(len(samples) / float(rate), 3),
            "path": str(out_path),
            "envelope": rms_envelope(samples, rate),
        }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _from_stream(stream: Any) -> tuple[np.ndarray, int]:
    """Normalise the various generator/object shapes the Kokoro wrappers return."""
    if isinstance(stream, tuple):
        return stream[0], int(stream[1])
    chunks, rate = [], settings.tts_sample_rate
    for item in stream:  # pragma: no cover - depends on wrapper
        if isinstance(item, tuple):
            chunks.append(np.asarray(item[0], dtype=np.float32))
            rate = int(item[1])
        else:
            chunks.append(np.asarray(item, dtype=np.float32))
    if not chunks:
        return np.zeros(0, dtype=np.float32), rate
    return np.concatenate(chunks), rate


def write_wav(path: Path, samples: np.ndarray, sample_rate: int) -> Path:
    pcm = np.clip(np.asarray(samples, dtype=np.float32), -1.0, 1.0)
    interleaved = (pcm * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(interleaved.tobytes())
    return path


def rms_envelope(samples: np.ndarray, sample_rate: int, window_ms: int = 60) -> list[float]:
    """Normalised RMS envelope (0..1) used for orb ``audio_level`` events."""
    pcm = np.asarray(samples, dtype=np.float32)
    if pcm.size == 0:
        return [0.0]
    window = max(1, int(sample_rate * window_ms / 1000))
    frames = len(pcm) // window
    if frames == 0:
        return [float(min(1.0, abs(pcm).mean() * 3.0))]
    trimmed = pcm[: frames * window].reshape(frames, window)
    levels = np.sqrt((trimmed.astype(np.float64) ** 2).mean(axis=1))
    peak = float(levels.max()) or 1.0
    return [round(float(min(1.0, level / peak * 0.95)), 4) for level in levels]


def _now_ms() -> int:
    import time

    return int(time.time() * 1000)


tts = KokoroTTS()
piper_tts = PiperTTS()
tone_tts = ToneTTS()