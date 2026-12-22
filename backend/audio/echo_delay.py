"""Bounded acoustic delay estimation for future echo cancellation.

Inputs must already share a sample rate and nominal clock timeline. The
estimator searches only non-negative acoustic delays: microphone echo must
follow, rather than precede, the submitted output reference.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True, slots=True)
class DelayEstimate:
    """Content-free delay-estimation result."""

    delay_samples: int
    delay_ms: float
    correlation: float
    peak_margin: float
    reliable: bool
    reason: str


def estimate_echo_delay(
    reference: np.ndarray,
    microphone: np.ndarray,
    *,
    sample_rate: int,
    min_delay_ms: float = 0.0,
    max_delay_ms: float = 300.0,
    min_correlation: float = 0.35,
    min_peak_margin: float = 0.04,
) -> DelayEstimate:
    """Estimate bounded delay using normalized cross-correlation.

    ``microphone[d:d+n]`` is compared with ``reference[:n]`` for each
    candidate delay ``d``. Signals are mean-centred globally and each lag is
    normalized by the energy in the overlapping windows.
    """
    rate = int(sample_rate)
    if rate < 1:
        raise ValueError("sample_rate must be positive")
    if min_delay_ms < 0.0:
        raise ValueError("min_delay_ms must be non-negative")
    if max_delay_ms <= min_delay_ms:
        raise ValueError("max_delay_ms must exceed min_delay_ms")
    if not 0.0 <= min_correlation <= 1.0:
        raise ValueError("min_correlation must be between zero and one")
    if min_peak_margin < 0.0:
        raise ValueError("min_peak_margin must be non-negative")

    render = _mono_finite(reference, "reference")
    captured = _mono_finite(microphone, "microphone")

    minimum = max(0, int(round(min_delay_ms * rate / 1000.0)))
    maximum = max(minimum, int(round(max_delay_ms * rate / 1000.0)))

    if render.size < 32 or captured.size < 32:
        return _unreliable(rate, minimum, "insufficient_samples")

    maximum = min(maximum, captured.size - 16)
    if maximum < minimum:
        return _unreliable(rate, minimum, "insufficient_overlap")

    render = render - float(np.mean(render))
    captured = captured - float(np.mean(captured))

    render_rms = float(np.sqrt(np.mean(render.astype(np.float64) ** 2)))
    captured_rms = float(
        np.sqrt(np.mean(captured.astype(np.float64) ** 2))
    )
    if render_rms < 1e-5:
        return _unreliable(rate, minimum, "reference_silent")
    if captured_rms < 1e-5:
        return _unreliable(rate, minimum, "microphone_silent")

    correlations = np.empty(maximum - minimum + 1, dtype=np.float64)

    for index, delay in enumerate(range(minimum, maximum + 1)):
        overlap = min(render.size, captured.size - delay)
        if overlap < 16:
            correlations[index] = 0.0
            continue

        left = render[:overlap].astype(np.float64, copy=False)
        right = captured[delay : delay + overlap].astype(
            np.float64,
            copy=False,
        )
        denominator = float(
            np.sqrt(np.dot(left, left) * np.dot(right, right))
        )
        correlations[index] = (
            float(np.dot(left, right)) / denominator
            if denominator > 1e-12
            else 0.0
        )

    peak_index = int(np.argmax(correlations))
    delay = minimum + peak_index
    correlation = float(correlations[peak_index])

    exclusion = max(1, int(round(rate * 0.005)))
    competitors = correlations.copy()
    lower = max(0, peak_index - exclusion)
    upper = min(competitors.size, peak_index + exclusion + 1)
    competitors[lower:upper] = -1.0
    second = (
        float(np.max(competitors))
        if competitors.size > upper - lower
        else -1.0
    )
    peak_margin = max(0.0, correlation - second)

    if peak_index in (0, correlations.size - 1):
        reason = "search_boundary"
        reliable = False
    elif correlation < min_correlation:
        reason = "weak_correlation"
        reliable = False
    elif peak_margin < min_peak_margin:
        reason = "ambiguous_peak"
        reliable = False
    else:
        reason = "ok"
        reliable = True

    return DelayEstimate(
        delay_samples=delay,
        delay_ms=delay * 1000.0 / rate,
        correlation=correlation,
        peak_margin=peak_margin,
        reliable=reliable,
        reason=reason,
    )


def _mono_finite(value: np.ndarray, name: str) -> np.ndarray:
    signal = np.asarray(value, dtype=np.float32)
    if signal.ndim == 2 and signal.shape[1] == 1:
        signal = signal[:, 0]
    elif signal.ndim != 1:
        raise ValueError(f"{name} must be mono")
    if not np.isfinite(signal).all():
        raise ValueError(f"{name} must contain only finite samples")
    return signal


def _unreliable(
    sample_rate: int,
    delay_samples: int,
    reason: str,
) -> DelayEstimate:
    return DelayEstimate(
        delay_samples=delay_samples,
        delay_ms=delay_samples * 1000.0 / sample_rate,
        correlation=0.0,
        peak_margin=0.0,
        reliable=False,
        reason=reason,
    )
