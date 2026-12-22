"""Bounded normalized-LMS acoustic echo cancellation."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True, slots=True)
class CancellationResult:
    residual: np.ndarray
    estimated_echo: np.ndarray
    filter_weights: np.ndarray
    echo_reduction_db: float
    adaptation_updates: int
    frozen_samples: int
    reliable: bool
    reason: str


def cancel_echo_nlms(
    reference: np.ndarray,
    microphone: np.ndarray,
    *,
    delay_samples: int,
    filter_length: int = 256,
    step_size: float = 0.15,
    regularization: float = 1e-6,
    minimum_reduction_db: float | None = 6.0,
    double_talk_ratio: float = 2.5,
    double_talk_hangover_ms: float = 120.0,
    initial_weights: np.ndarray | None = None,
    adaptation_enabled: bool = True,
) -> CancellationResult:
    """Cancel delayed render echo with a bounded normalized-LMS filter."""
    render = _mono_finite(reference, "reference")
    captured = _mono_finite(microphone, "microphone")

    if render.shape != captured.shape:
        raise ValueError("reference and microphone lengths must match")
    if delay_samples < 0:
        raise ValueError("delay_samples must be non-negative")
    if filter_length < 8:
        raise ValueError("filter_length must be at least eight")
    if not 0.0 < step_size <= 1.0:
        raise ValueError("step_size must be in (0, 1]")
    if regularization <= 0.0:
        raise ValueError("regularization must be positive")
    if double_talk_ratio <= 1.0:
        raise ValueError("double_talk_ratio must exceed one")
    if double_talk_hangover_ms < 0.0:
        raise ValueError("double_talk_hangover_ms must be non-negative")
    if minimum_reduction_db is None and initial_weights is None:
        raise ValueError(
            "prevalidated mode requires initial_weights"
        )
    if not adaptation_enabled and initial_weights is None:
        raise ValueError(
            "fixed-filter mode requires initial_weights"
        )
    if render.size < delay_samples + filter_length * 2:
        return _unreliable(captured, "insufficient_samples")

    history = np.zeros(filter_length, dtype=np.float64)
    if initial_weights is None:
        weights = np.zeros(filter_length, dtype=np.float64)
    else:
        supplied = np.asarray(initial_weights, dtype=np.float64)
        if supplied.ndim != 1 or supplied.size != filter_length:
            raise ValueError(
                "initial_weights must match filter_length"
            )
        if not np.isfinite(supplied).all():
            raise ValueError(
                "initial_weights must contain only finite values"
            )
        weights = np.array(supplied, dtype=np.float64, copy=True)

    residual = np.empty(captured.size, dtype=np.float32)
    estimated = np.empty(captured.size, dtype=np.float32)
    updates = 0
    frozen_samples = 0
    freeze_remaining = 0
    echo_power = 0.0
    error_power = 0.0
    microphone_power = 0.0
    power_alpha = 0.01
    warmup_updates = max(filter_length * 4, 2048)
    hangover_samples = int(round(
        double_talk_hangover_ms * 16.0
    ))

    render64 = render.astype(np.float64, copy=False)
    captured64 = captured.astype(np.float64, copy=False)

    for index in range(captured.size):
        source_index = index - delay_samples
        current = (
            float(render64[source_index])
            if 0 <= source_index < render64.size
            else 0.0
        )

        history[1:] = history[:-1]
        history[0] = current

        echo = float(np.dot(weights, history))
        error = float(captured64[index] - echo)

        estimated[index] = echo
        residual[index] = error

        energy = float(np.dot(history, history))

        echo_power = (
            (1.0 - power_alpha) * echo_power
            + power_alpha * echo * echo
        )
        error_power = (
            (1.0 - power_alpha) * error_power
            + power_alpha * error * error
        )
        microphone_power = (
            (1.0 - power_alpha) * microphone_power
            + power_alpha * captured64[index] * captured64[index]
        )

        # Adapt unconditionally during initial convergence. Afterwards, freeze
        # while residual energy substantially exceeds the learned echo estimate.
        # The microphone-power check avoids treating quiet numerical residue as
        # double talk.
        double_talk = (
            updates >= warmup_updates
            and microphone_power > 1e-7
            and error_power
            > double_talk_ratio * max(echo_power, 1e-8)
        )
        if double_talk:
            freeze_remaining = max(
                freeze_remaining,
                hangover_samples,
            )

        if not adaptation_enabled:
            # A validated foreground filter must remain immutable during
            # residual classification. Re-learning from TTS leakage in every
            # polling window can corrupt the calibrated echo path.
            frozen_samples += 1
        elif freeze_remaining > 0:
            frozen_samples += 1
            freeze_remaining -= 1
        elif energy > regularization * 10.0:
            weights += (
                step_size
                * error
                * history
                / (energy + regularization)
            )
            updates += 1

        if not np.isfinite(weights).all():
            return _unreliable(captured, "adaptation_unstable")

    active = np.abs(render) > 1e-5
    active[: min(active.size, delay_samples + filter_length)] = False

    if int(np.count_nonzero(active)) < filter_length:
        return _unreliable(captured, "insufficient_reference_activity")

    before = float(np.mean(captured64[active] ** 2))
    after = float(
        np.mean(residual[active].astype(np.float64) ** 2)
    )
    reduction = float(
        10.0 * np.log10((before + 1e-12) / (after + 1e-12))
    )

    if minimum_reduction_db is None:
        # The supplied coefficients were validated separately on echo-only
        # audio. During double talk, preserving near-end speech prevents total
        # residual-energy reduction from being a meaningful quality metric.
        reliable = True
        reason = "prevalidated_path"
    elif updates < filter_length:
        reliable = False
        reason = "insufficient_adaptation"
    elif reduction < minimum_reduction_db:
        reliable = False
        reason = "insufficient_echo_reduction"
    else:
        reliable = True
        reason = "ok"

    residual.setflags(write=False)
    estimated.setflags(write=False)
    returned_weights = weights.astype(np.float32, copy=True)
    returned_weights.setflags(write=False)
    return CancellationResult(
        residual=residual,
        estimated_echo=estimated,
        filter_weights=returned_weights,
        echo_reduction_db=reduction,
        adaptation_updates=updates,
        frozen_samples=frozen_samples,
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
    microphone: np.ndarray,
    reason: str,
) -> CancellationResult:
    residual = np.array(microphone, dtype=np.float32, copy=True)
    estimated = np.zeros_like(residual)
    residual.setflags(write=False)
    estimated.setflags(write=False)
    empty_weights = np.zeros(0, dtype=np.float32)
    empty_weights.setflags(write=False)
    return CancellationResult(
        residual=residual,
        estimated_echo=estimated,
        filter_weights=empty_weights,
        echo_reduction_db=0.0,
        adaptation_updates=0,
        frozen_samples=0,
        reliable=False,
        reason=reason,
    )
