"""Microphone capture and energy-based voice activity detection.

Uses ``sounddevice`` (PortAudio). On a machine with no input device the class
reports itself unavailable instead of raising, so the assistant loop can fall
back to text/API-triggered interaction instead of crashing at startup.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

import numpy as np

from ..core.config import settings
from .base_shim import sd

logger = logging.getLogger("echomem.mic")


@dataclass(frozen=True, slots=True)
class CapturedChunk:
    """Immutable microphone chunk with PortAudio timing metadata."""

    sequence: int
    sample_rate: int
    adc_time: float | None
    current_time: float | None
    captured_monotonic: float
    overflowed: bool
    samples: np.ndarray


class MicUnavailable(RuntimeError):
    """Raised when no usable input device exists."""


class Microphone:
    """Always-on ring buffer with a blocking reader thread."""

    def __init__(
        self,
        device: str | None = None,
        sample_rate: int | None = None,
        channels: int | None = None,
    ) -> None:
        self.device = device if device is not None else settings.mic_device
        self.sample_rate = int(sample_rate or settings.mic_sample_rate)
        self.channels = int(channels or settings.mic_channels)
        self._stream: Any = None
        self._buffer: deque[np.ndarray] = deque()
        self._timed_chunks: deque[CapturedChunk] = deque()
        self._max_chunks = 400
        self._lock = threading.Lock()
        self._frames_read = 0
        self._next_chunk_sequence = 0
        self._timing_continuous = True

    # --------------------------------------------------------------- probing
    def available(self) -> tuple[bool, str]:
        if sd is None:
            return False, "python package 'sounddevice' not installed"
        try:
            devices = sd.query_devices()
        except Exception as exc:
            return False, f"portaudio unavailable: {exc}"
        try:
            default_input = sd.query_devices(kind="input")
        except Exception:
            default_input = None
        if default_input is None:
            return False, "no default input device (microphone) present"
        return True, f"input device ready: {default_input.get('name', 'default')}"

    def describe(self) -> dict[str, Any]:
        ok, detail = self.available()
        devices: list[dict[str, Any]] = []
        if sd is not None and ok:
            try:
                devices = [
                    {"index": d["index"], "name": d["name"], "channels": d["max_input_channels"]}
                    for d in sd.query_devices()
                    if d.get("max_input_channels", 0) > 0
                ]
            except Exception:
                devices = []
        return {
            "engine": "sounddevice",
            "sample_rate": self.sample_rate,
            "channels": self.channels,
            "available": ok,
            "detail": detail,
            "devices": devices,
            "running": self._stream is not None,
        }

    # ------------------------------------------------------------- lifecycle
    def start(self) -> None:
        if sd is None:
            raise MicUnavailable("sounddevice not installed")
        ok, detail = self.available()
        if not ok:
            raise MicUnavailable(detail)
        if self._stream is not None:
            return

        def _callback(indata: np.ndarray, frames: int, time_info: Any, status: Any) -> None:
            if status:
                logger.debug("mic status %s", status)

            pcm = (
                indata[:, 0].copy()
                if indata.ndim > 1
                else indata.copy()
            ).astype(np.float32, copy=False)
            timed_pcm = np.array(pcm, dtype=np.float32, copy=True)
            timed_pcm.setflags(write=False)

            adc_time = _time_value(time_info, "inputBufferAdcTime")
            current_time = _time_value(time_info, "currentTime")
            overflowed = bool(getattr(status, "input_overflow", False))

            with self._lock:
                self._buffer.append(pcm)
                self._timed_chunks.append(
                    CapturedChunk(
                        sequence=self._next_chunk_sequence,
                        sample_rate=self.sample_rate,
                        adc_time=adc_time,
                        current_time=current_time,
                        captured_monotonic=time.monotonic(),
                        overflowed=overflowed,
                        samples=timed_pcm,
                    )
                )
                self._next_chunk_sequence += 1
                if overflowed:
                    self._timing_continuous = False
                while len(self._buffer) > self._max_chunks:
                    self._buffer.popleft()
                while len(self._timed_chunks) > self._max_chunks:
                    self._timed_chunks.popleft()

        device_index = self._resolve_device_index()
        self._stream = sd.InputStream(
            samplerate=self.sample_rate,
            channels=self.channels,
            dtype="float32",
            blocksize=int(self.sample_rate * 0.1),
            device=device_index,
            callback=_callback,
        )
        self._stream.start()
        logger.info("microphone started", extra={"echomem": {"rate": self.sample_rate}})

    def stop(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception as exc:  # pragma: no cover
                logger.debug("mic stop error: %s", exc)
            self._stream = None
            with self._lock:
                self._buffer.clear()
                self._timed_chunks.clear()
                self._timing_continuous = True

    @property
    def running(self) -> bool:
        return self._stream is not None

    def input_device_identity(self) -> str | None:
        """Return a content-free identity for the active/configured input."""
        if sd is None:
            return None
        resolved = self._resolve_device_index()
        if resolved is None:
            try:
                resolved = int(sd.default.device[0])
            except (AttributeError, IndexError, TypeError, ValueError):
                return None
        try:
            info = sd.query_devices(resolved)
            hostapi = int(info.get("hostapi", -1))
            channels = int(info.get("max_input_channels", 0))
        except Exception:
            return None
        if channels < 1:
            return None
        return f"portaudio:{hostapi}:input:{int(resolved)}"

    def _resolve_device_index(self) -> Any:
        if self.device in (None, "", "default"):
            return None
        try:
            return int(self.device)
        except (TypeError, ValueError):
            if sd is None:
                return None
            for item in sd.query_devices():
                if item.get("name") == self.device:
                    return item.get("index")
            return None

    # ----------------------------------------------------------------- reads
    def read(self, seconds: float | None = None) -> np.ndarray:
        """Return buffered audio (chronological), optionally the last N seconds."""
        with self._lock:
            if not self._buffer:
                return np.zeros(0, dtype=np.float32)
            pcm = np.concatenate(list(self._buffer))
        if seconds:
            keep = int(seconds * self.sample_rate)
            pcm = pcm[-keep:]
        return pcm.astype(np.float32, copy=False)

    def clear(self) -> None:
        with self._lock:
            self._buffer.clear()
            self._timed_chunks.clear()
            self._timing_continuous = True

    def timed_chunks(self) -> tuple[CapturedChunk, ...]:
        """Return a stable snapshot for future AEC alignment."""
        with self._lock:
            return tuple(self._timed_chunks)

    def timing_status(self) -> dict[str, int | bool]:
        """Return content-free timing diagnostics."""
        with self._lock:
            return {
                "chunks": len(self._timed_chunks),
                "continuous": self._timing_continuous,
                "next_sequence": self._next_chunk_sequence,
            }

    def level(self) -> float:
        """Quick normalised RMS of the most recent 200 ms."""
        pcm = self.read(0.2)
        if pcm.size == 0:
            return 0.0
        return float(min(1.0, float(np.sqrt(np.mean(pcm.astype(np.float64) ** 2))) * 6.0))


def _time_value(time_info: Any, name: str) -> float | None:
    """Read one finite PortAudio timestamp from object or mapping forms."""
    try:
        value = (
            time_info.get(name)
            if hasattr(time_info, "get")
            else getattr(time_info, name)
        )
        parsed = float(value)
    except (AttributeError, TypeError, ValueError):
        return None
    return parsed if np.isfinite(parsed) else None


class VoiceActivityDetector:
    """Hysteresis-based energy VAD tuned for short dictation utterances."""

    def __init__(
        self,
        start_threshold: float | None = None,
        end_threshold: float | None = None,
        silence_s: float | None = None,
        max_seconds: float | None = None,
    ) -> None:
        self.start_threshold = float(start_threshold or settings.vad_start_threshold)
        self.end_threshold = float(end_threshold or settings.vad_end_threshold)
        self.silence_s = float(silence_s or settings.vad_silence_s)
        self.max_seconds = float(max_seconds or settings.max_utterance_s)

    def _rms(self, pcm: np.ndarray) -> float:
        if pcm.size == 0:
            return 0.0
        return float(np.sqrt(np.mean(np.asarray(pcm, dtype=np.float64) ** 2)))

    async def wait_for_speech(self, mic: Microphone, timeout: float | None = None) -> bool:
        """Block until speech energy exceeds the start threshold."""
        import asyncio

        deadline = time.time() + float(timeout or settings.listen_timeout_s)
        while time.time() < deadline:
            if self._rms(mic.read(0.25)) >= self.start_threshold:
                return True
            await asyncio.sleep(0.08)
        return False

    async def capture_utterance(
        self,
        mic: Microphone,
        on_level: Any = None,
        speech_timeout_s: float | None = None,
    ) -> tuple[np.ndarray, bool]:
        """Record until the speaker stops; returns ``(pcm, speech_detected)``."""
        import asyncio

        timeout = (
            settings.listen_timeout_s
            if speech_timeout_s is None
            else max(0.1, float(speech_timeout_s))
        )
        # Start from a clean buffer so the returned utterance does not include
        # stale wake-word or previous-session audio.
        mic.clear()
        if not await self.wait_for_speech(mic, timeout):
            return np.zeros(0, dtype=np.float32), False

        # Preserve a short pre-roll containing the detected speech onset.
        # The previous implementation cleared the buffer here and could delete
        # the first word, including words such as "extension".
        pre_roll = mic.read(0.45).copy()
        mic.clear()

        started = time.monotonic()
        last_voice = started
        voiced_windows = 0

        while time.monotonic() - started < self.max_seconds:
            await asyncio.sleep(0.06)
            window = mic.read(0.3)
            energy = self._rms(window)

            if on_level is not None:
                await on_level(min(1.0, energy * 6.0))

            if energy >= self.end_threshold:
                last_voice = time.monotonic()
                voiced_windows += 1
            elif (
                voiced_windows >= 2
                and time.monotonic() - last_voice >= self.silence_s
            ):
                break

        recorded = mic.read().copy()
        if pre_roll.size and recorded.size:
            pcm = np.concatenate((pre_roll, recorded))
        elif pre_roll.size:
            pcm = pre_roll
        else:
            pcm = recorded

        duration_s = pcm.size / max(1, mic.sample_rate)
        logger.info(
            "utterance captured",
            extra={
                "echomem": {
                    "duration_s": round(duration_s, 3),
                    "voiced_windows": voiced_windows,
                    "end_threshold": self.end_threshold,
                    "silence_s": self.silence_s,
                }
            },
        )
        return pcm.astype(np.float32, copy=False), voiced_windows >= 2


mic = Microphone()


