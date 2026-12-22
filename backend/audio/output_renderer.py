"""Deterministic block renderer for callback-driven audio playback.

The renderer copies mono PCM into fixed-size output blocks and publishes the
exact block, including terminal zero padding, to a RenderReferenceBuffer.
It performs no device I/O itself.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Callable

import numpy as np

from .render_reference import RenderReferenceBuffer


@dataclass(frozen=True, slots=True)
class RenderResult:
    """Outcome of filling one output callback block."""

    written_samples: int
    complete: bool
    reference_accepted: bool


class OutputBlockRenderer:
    """Render one immutable mono signal into sequential callback blocks."""

    def __init__(
        self,
        samples: np.ndarray,
        sample_rate: int,
        reference: RenderReferenceBuffer,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        rate = int(sample_rate)
        if rate < 1:
            raise ValueError("sample_rate must be positive")

        pcm = np.asarray(samples, dtype=np.float32)
        if pcm.ndim == 2 and pcm.shape[1] == 1:
            pcm = pcm[:, 0]
        elif pcm.ndim != 1:
            raise ValueError("playback samples must be mono")
        if not np.isfinite(pcm).all():
            raise ValueError("playback samples must contain only finite values")

        self._samples = np.array(pcm, dtype=np.float32, copy=True)
        self._samples.setflags(write=False)
        self._sample_rate = rate
        self._reference = reference
        self._clock = clock
        self._offset = 0
        self._generation = reference.begin()
        self._invalidated = False

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def sample_rate(self) -> int:
        return self._sample_rate

    @property
    def complete(self) -> bool:
        return self._offset >= self._samples.size

    @property
    def offset(self) -> int:
        return self._offset

    def render(self, outdata: np.ndarray, *, dac_time: float) -> RenderResult:
        """Fill one mono output block and publish exactly what was submitted."""
        output = np.asarray(outdata)
        if output.dtype != np.float32:
            raise ValueError("output block must use float32")
        if output.ndim == 2 and output.shape[1] == 1:
            mono = output[:, 0]
        elif output.ndim == 1:
            mono = output
        else:
            raise ValueError("output block must be mono")
        if not output.flags.writeable:
            raise ValueError("output block must be writeable")
        if not math.isfinite(float(dac_time)):
            self.invalidate()
            raise ValueError("dac_time must be finite")

        mono.fill(0.0)
        remaining = max(0, self._samples.size - self._offset)
        written = min(mono.size, remaining)
        if written:
            mono[:written] = self._samples[
                self._offset : self._offset + written
            ]
            self._offset += written

        accepted = False
        if not self._invalidated:
            accepted = self._reference.append(
                mono,
                sample_rate=self._sample_rate,
                dac_time=float(dac_time),
                captured_monotonic=float(self._clock()),
                generation=self._generation,
            )
            if not accepted:
                self._invalidated = True

        return RenderResult(
            written_samples=written,
            complete=self.complete,
            reference_accepted=accepted,
        )

    def invalidate(self) -> None:
        """Fail closed after output underflow, callback failure, or cancellation."""
        if not self._invalidated:
            self._invalidated = True
            self._reference.invalidate()
