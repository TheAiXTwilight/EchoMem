"""Fail-closed tracking of previously validated acoustic echo delay."""

from __future__ import annotations

import statistics
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable

from .echo_delay import DelayEstimate


@dataclass(frozen=True, slots=True)
class TrackedDelay:
    delay_samples: int
    delay_ms: float
    observations: int
    age_s: float


class EchoDelayTracker:
    """Retain stable reliable delay observations for short-term reuse."""

    def __init__(
        self,
        *,
        sample_rate: int,
        max_observations: int = 5,
        maximum_jump_ms: float = 20.0,
        maximum_age_s: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if sample_rate < 1:
            raise ValueError("sample_rate must be positive")
        if max_observations < 1:
            raise ValueError("max_observations must be positive")
        if maximum_jump_ms <= 0.0:
            raise ValueError("maximum_jump_ms must be positive")
        if maximum_age_s <= 0.0:
            raise ValueError("maximum_age_s must be positive")

        self.sample_rate = int(sample_rate)
        self.maximum_jump_ms = float(maximum_jump_ms)
        self.maximum_age_s = float(maximum_age_s)
        self._clock = clock
        self._observations: deque[tuple[int, float]] = deque(
            maxlen=int(max_observations)
        )

    def observe(self, estimate: DelayEstimate) -> bool:
        """Accept one reliable, stable delay estimate."""
        if not estimate.reliable or estimate.reason != "ok":
            return False
        if estimate.delay_samples < 0:
            return False

        now = float(self._clock())
        self._expire(now)

        if self._observations:
            current = statistics.median(
                samples for samples, _ in self._observations
            )
            jump_ms = (
                abs(estimate.delay_samples - current)
                * 1000.0
                / self.sample_rate
            )
            if jump_ms > self.maximum_jump_ms:
                return False

        self._observations.append(
            (int(estimate.delay_samples), now)
        )
        return True

    def current(self) -> TrackedDelay | None:
        """Return current median delay, or None when unavailable/stale."""
        now = float(self._clock())
        self._expire(now)
        if not self._observations:
            return None

        samples = int(round(statistics.median(
            value for value, _ in self._observations
        )))
        newest = max(timestamp for _, timestamp in self._observations)

        return TrackedDelay(
            delay_samples=samples,
            delay_ms=samples * 1000.0 / self.sample_rate,
            observations=len(self._observations),
            age_s=max(0.0, now - newest),
        )

    def clear(self) -> None:
        self._observations.clear()

    def _expire(self, now: float) -> None:
        while (
            self._observations
            and now - self._observations[0][1]
            > self.maximum_age_s
        ):
            self._observations.popleft()
