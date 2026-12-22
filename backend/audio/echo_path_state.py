"""Bounded process-local state for a validated acoustic echo path."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable

import numpy as np

from .echo_cancel import CancellationResult
from .echo_delay import DelayEstimate


@dataclass(frozen=True, slots=True)
class EchoPathSnapshot:
    delay_samples: int
    delay_ms: float
    sample_rate: int
    filter_length: int
    input_device: str
    output_device: str
    weights: np.ndarray
    age_s: float


class EchoPathState:
    """Retain a validated delay and adaptive-filter state fail-closed."""

    def __init__(
        self,
        *,
        maximum_age_s: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if maximum_age_s <= 0.0:
            raise ValueError("maximum_age_s must be positive")
        self.maximum_age_s = float(maximum_age_s)
        self._clock = clock
        self._snapshot: EchoPathSnapshot | None = None
        self._stored_at: float | None = None
        self._invalid_reason: str | None = None

    @property
    def invalid_reason(self) -> str | None:
        return self._invalid_reason

    def calibrate(
        self,
        *,
        delay: DelayEstimate,
        cancellation: CancellationResult,
        sample_rate: int,
        input_device: str,
        output_device: str,
    ) -> bool:
        """Store state only after reliable delay and echo-only cancellation."""
        rate = int(sample_rate)
        if rate < 1:
            raise ValueError("sample_rate must be positive")
        if not input_device:
            raise ValueError("input_device must be non-empty")
        if not output_device:
            raise ValueError("output_device must be non-empty")

        if not delay.reliable or delay.reason != "ok":
            self.invalidate("delay_unreliable")
            return False
        if (
            not cancellation.reliable
            or cancellation.reason != "ok"
        ):
            self.invalidate("cancellation_unreliable")
            return False
        if cancellation.filter_weights.size < 8:
            self.invalidate("filter_missing")
            return False
        if not np.isfinite(
            cancellation.filter_weights
        ).all():
            self.invalidate("filter_nonfinite")
            return False

        weights = np.array(
            cancellation.filter_weights,
            dtype=np.float32,
            copy=True,
        )
        weights.setflags(write=False)
        now = float(self._clock())

        self._snapshot = EchoPathSnapshot(
            delay_samples=int(delay.delay_samples),
            delay_ms=delay.delay_samples * 1000.0 / rate,
            sample_rate=rate,
            filter_length=weights.size,
            input_device=str(input_device),
            output_device=str(output_device),
            weights=weights,
            age_s=0.0,
        )
        self._stored_at = now
        self._invalid_reason = None
        return True

    def current(
        self,
        *,
        sample_rate: int,
        filter_length: int,
        input_device: str,
        output_device: str,
    ) -> EchoPathSnapshot | None:
        """Return state only when the complete runtime identity still matches."""
        snapshot = self._snapshot
        stored_at = self._stored_at
        if snapshot is None or stored_at is None:
            return None

        now = float(self._clock())
        age = max(0.0, now - stored_at)
        if age > self.maximum_age_s:
            self.invalidate("expired")
            return None
        if int(sample_rate) != snapshot.sample_rate:
            self.invalidate("sample_rate_changed")
            return None
        if int(filter_length) != snapshot.filter_length:
            self.invalidate("filter_length_changed")
            return None
        if str(input_device) != snapshot.input_device:
            self.invalidate("input_device_changed")
            return None
        if str(output_device) != snapshot.output_device:
            self.invalidate("output_device_changed")
            return None

        weights = np.array(
            snapshot.weights,
            dtype=np.float32,
            copy=True,
        )
        weights.setflags(write=False)
        return EchoPathSnapshot(
            delay_samples=snapshot.delay_samples,
            delay_ms=snapshot.delay_ms,
            sample_rate=snapshot.sample_rate,
            filter_length=snapshot.filter_length,
            input_device=snapshot.input_device,
            output_device=snapshot.output_device,
            weights=weights,
            age_s=age,
        )

    def invalidate(self, reason: str) -> None:
        self._snapshot = None
        self._stored_at = None
        self._invalid_reason = str(reason or "unspecified")
