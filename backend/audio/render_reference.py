"""Bounded in-memory reference frames for future acoustic echo cancellation.

This module does not perform playback, capture, VAD, or echo cancellation.
Audio output callbacks may later publish the exact samples submitted to the
output device. Consumers can inspect an immutable snapshot belonging to one
playback generation.

Reference audio is intentionally process-local and bounded. It is never
persisted, logged, indexed, embedded, or returned through an API.
"""

from __future__ import annotations

import math
import threading
from collections import deque
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True, slots=True)
class RenderFrame:
    """One immutable mono output frame with callback timing metadata."""

    generation: int
    sequence: int
    sample_rate: int
    dac_time: float
    captured_monotonic: float
    samples: np.ndarray


class RenderReferenceBuffer:
    """Thread-safe bounded buffer split into explicit playback generations."""

    def __init__(self, max_frames: int = 500) -> None:
        if int(max_frames) < 1:
            raise ValueError("max_frames must be positive")
        self._frames: deque[RenderFrame] = deque(maxlen=int(max_frames))
        self._lock = threading.Lock()
        self._generation = 0
        self._next_sequence = 0
        self._continuous = False

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    @property
    def continuous(self) -> bool:
        with self._lock:
            return self._continuous

    def begin(self) -> int:
        """Start a new playback generation and discard every stale frame."""
        with self._lock:
            self._generation += 1
            self._next_sequence = 0
            self._frames.clear()
            self._continuous = True
            return self._generation

    def invalidate(self) -> None:
        """Fail closed after a callback error, fallback, or timing discontinuity."""
        with self._lock:
            self._continuous = False
            self._frames.clear()

    def append(
        self,
        samples: np.ndarray,
        *,
        sample_rate: int,
        dac_time: float,
        captured_monotonic: float,
        generation: int,
    ) -> bool:
        """Append one output frame.

        Returns ``False`` rather than accepting data from a stale generation or
        an invalidated stream.
        """
        rate = int(sample_rate)
        if rate < 1:
            raise ValueError("sample_rate must be positive")
        if not math.isfinite(float(dac_time)):
            raise ValueError("dac_time must be finite")
        if not math.isfinite(float(captured_monotonic)):
            raise ValueError("captured_monotonic must be finite")

        pcm = np.asarray(samples, dtype=np.float32)
        if pcm.ndim == 2 and pcm.shape[1] == 1:
            pcm = pcm[:, 0]
        elif pcm.ndim != 1:
            raise ValueError("render reference must be mono")
        if not np.isfinite(pcm).all():
            raise ValueError("render reference must contain only finite samples")

        owned = np.array(pcm, dtype=np.float32, copy=True)
        owned.setflags(write=False)

        with self._lock:
            if generation != self._generation or not self._continuous:
                return False
            frame = RenderFrame(
                generation=self._generation,
                sequence=self._next_sequence,
                sample_rate=rate,
                dac_time=float(dac_time),
                captured_monotonic=float(captured_monotonic),
                samples=owned,
            )
            self._frames.append(frame)
            self._next_sequence += 1
            return True

    def snapshot(self, generation: int | None = None) -> tuple[RenderFrame, ...]:
        """Return immutable frame records from the requested generation."""
        with self._lock:
            selected = self._generation if generation is None else int(generation)
            return tuple(
                frame for frame in self._frames
                if frame.generation == selected
            )

    def status(self) -> dict[str, int | bool]:
        """Return content-free health metadata suitable for diagnostics."""
        with self._lock:
            return {
                "generation": self._generation,
                "frames": len(self._frames),
                "continuous": self._continuous,
            }


render_reference = RenderReferenceBuffer()


__all__ = [
    "RenderFrame",
    "RenderReferenceBuffer",
    "render_reference",
]
