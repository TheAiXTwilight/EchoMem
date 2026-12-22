from __future__ import annotations

import numpy as np

from backend.audio.echo_cancel import CancellationResult
from backend.audio.echo_delay import DelayEstimate
from backend.audio.echo_path_state import EchoPathState


def _delay(reliable: bool = True) -> DelayEstimate:
    return DelayEstimate(
        delay_samples=928,
        delay_ms=58.0,
        correlation=0.6,
        peak_margin=0.3,
        reliable=reliable,
        reason="ok" if reliable else "weak_correlation",
    )


def _cancellation(
    reliable: bool = True,
) -> CancellationResult:
    residual = np.zeros(100, dtype=np.float32)
    echo = np.zeros(100, dtype=np.float32)
    weights = np.linspace(
        -0.2,
        0.2,
        64,
        dtype=np.float32,
    )
    residual.setflags(write=False)
    echo.setflags(write=False)
    weights.setflags(write=False)
    return CancellationResult(
        residual=residual,
        estimated_echo=echo,
        filter_weights=weights,
        echo_reduction_db=12.0 if reliable else 0.2,
        adaptation_updates=5000,
        frozen_samples=0,
        reliable=reliable,
        reason="ok" if reliable else "insufficient_echo_reduction",
    )


def _calibrate(state: EchoPathState) -> bool:
    return state.calibrate(
        delay=_delay(),
        cancellation=_cancellation(),
        sample_rate=16000,
        input_device="input-a",
        output_device="output-a",
    )


def test_state_returns_immutable_copy_for_matching_runtime() -> None:
    now = [100.0]
    state = EchoPathState(
        maximum_age_s=60.0,
        clock=lambda: now[0],
    )
    assert _calibrate(state)

    now[0] = 103.5
    snapshot = state.current(
        sample_rate=16000,
        filter_length=64,
        input_device="input-a",
        output_device="output-a",
    )

    assert snapshot is not None
    assert snapshot.delay_samples == 928
    assert snapshot.delay_ms == 58.0
    assert snapshot.age_s == 3.5
    assert not snapshot.weights.flags.writeable

    copied = snapshot.weights
    assert not np.shares_memory(
        copied,
        _cancellation().filter_weights,
    )


def test_unreliable_calibration_clears_existing_state() -> None:
    state = EchoPathState()
    assert _calibrate(state)

    accepted = state.calibrate(
        delay=_delay(reliable=False),
        cancellation=_cancellation(),
        sample_rate=16000,
        input_device="input-a",
        output_device="output-a",
    )

    assert accepted is False
    assert state.invalid_reason == "delay_unreliable"
    assert state.current(
        sample_rate=16000,
        filter_length=64,
        input_device="input-a",
        output_device="output-a",
    ) is None


def test_state_expires() -> None:
    now = [10.0]
    state = EchoPathState(
        maximum_age_s=5.0,
        clock=lambda: now[0],
    )
    assert _calibrate(state)

    now[0] = 16.0
    assert state.current(
        sample_rate=16000,
        filter_length=64,
        input_device="input-a",
        output_device="output-a",
    ) is None
    assert state.invalid_reason == "expired"


def test_runtime_mismatch_invalidates_state() -> None:
    cases = [
        (
            {
                "sample_rate": 24000,
                "filter_length": 64,
                "input_device": "input-a",
                "output_device": "output-a",
            },
            "sample_rate_changed",
        ),
        (
            {
                "sample_rate": 16000,
                "filter_length": 128,
                "input_device": "input-a",
                "output_device": "output-a",
            },
            "filter_length_changed",
        ),
        (
            {
                "sample_rate": 16000,
                "filter_length": 64,
                "input_device": "input-b",
                "output_device": "output-a",
            },
            "input_device_changed",
        ),
        (
            {
                "sample_rate": 16000,
                "filter_length": 64,
                "input_device": "input-a",
                "output_device": "output-b",
            },
            "output_device_changed",
        ),
    ]

    for arguments, reason in cases:
        state = EchoPathState()
        assert _calibrate(state)
        assert state.current(**arguments) is None
        assert state.invalid_reason == reason
