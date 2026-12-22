from __future__ import annotations

import numpy as np
import pytest

from backend.audio.barge_in import BargeInCoordinator
from backend.audio.echo_cancel import CancellationResult
from backend.audio.echo_delay import DelayEstimate
from backend.core.config import settings


def _delay() -> DelayEstimate:
    return DelayEstimate(
        delay_samples=928,
        delay_ms=58.0,
        correlation=0.6,
        peak_margin=0.3,
        reliable=True,
        reason="ok",
    )


def _cancellation() -> CancellationResult:
    residual = np.zeros(100, dtype=np.float32)
    echo = np.zeros(100, dtype=np.float32)
    weights = np.zeros(512, dtype=np.float32)
    for value in (residual, echo, weights):
        value.setflags(write=False)
    return CancellationResult(
        residual=residual,
        estimated_echo=echo,
        filter_weights=weights,
        echo_reduction_db=18.0,
        adaptation_updates=20000,
        frozen_samples=0,
        reliable=True,
        reason="ok",
    )


def test_disabled_coordinator_rejects_valid_calibration(monkeypatch) -> None:
    monkeypatch.setattr(settings, "barge_in_enabled", False)
    coordinator = BargeInCoordinator()

    accepted = coordinator.calibrate(
        delay=_delay(),
        cancellation=_cancellation(),
        sample_rate=16000,
        input_device="input",
        output_device="output",
    )

    assert accepted is False
    assert coordinator.status() == {
        "enabled": False,
        "armed": False,
        "reason": "disabled",
        "interrupt_capable": False,
    }


def test_enabled_coordinator_returns_only_matching_state(monkeypatch) -> None:
    monkeypatch.setattr(settings, "barge_in_enabled", True)
    coordinator = BargeInCoordinator()

    assert coordinator.calibrate(
        delay=_delay(),
        cancellation=_cancellation(),
        sample_rate=16000,
        input_device="input",
        output_device="output",
    )

    snapshot = coordinator.current(
        sample_rate=16000,
        filter_length=512,
        input_device="input",
        output_device="output",
    )
    assert snapshot is not None
    assert snapshot.delay_samples == 928
    assert snapshot.weights.shape == (512,)
    assert coordinator.status() == {
        "enabled": True,
        "armed": True,
        "reason": "calibrated",
        "interrupt_capable": False,
    }


def test_runtime_mismatch_disarms_coordinator(monkeypatch) -> None:
    monkeypatch.setattr(settings, "barge_in_enabled", True)
    coordinator = BargeInCoordinator()
    assert coordinator.calibrate(
        delay=_delay(),
        cancellation=_cancellation(),
        sample_rate=16000,
        input_device="input",
        output_device="output",
    )

    assert coordinator.current(
        sample_rate=16000,
        filter_length=512,
        input_device="changed",
        output_device="output",
    ) is None
    assert coordinator.status()["armed"] is False
    assert coordinator.status()["reason"] == "input_device_changed"


def test_invalidation_removes_interrupt_eligibility(monkeypatch) -> None:
    monkeypatch.setattr(settings, "barge_in_enabled", True)
    coordinator = BargeInCoordinator()
    assert coordinator.calibrate(
        delay=_delay(),
        cancellation=_cancellation(),
        sample_rate=16000,
        input_device="input",
        output_device="output",
    )

    coordinator.invalidate("playback_fallback")

    status = coordinator.status()
    assert status["armed"] is False
    assert status["reason"] == "playback_fallback"
    assert status["interrupt_capable"] is False


def test_completed_playback_observation_arms_valid_echo_path(
    monkeypatch,
) -> None:
    from backend.audio.mic import CapturedChunk
    from backend.audio.render_reference import RenderFrame

    monkeypatch.setattr(settings, "barge_in_enabled", True)
    coordinator = BargeInCoordinator()

    rate = 16000
    count = 16000
    delay_samples = 928
    rng = np.random.default_rng(20261219)

    reference = rng.normal(
        0.0,
        0.12,
        count,
    ).astype(np.float32)
    reference = np.convolve(
        reference,
        np.array([0.2, 0.6, 0.2], dtype=np.float32),
        mode="same",
    ).astype(np.float32)

    delayed = np.concatenate(
        (
            np.zeros(delay_samples, dtype=np.float32),
            reference,
        )
    )[:count]
    microphone = np.convolve(
        delayed,
        np.array(
            [0.58, -0.18, 0.09, 0.04],
            dtype=np.float32,
        ),
        mode="full",
    )[:count].astype(np.float32)

    reference.setflags(write=False)
    microphone.setflags(write=False)

    frames = (
        RenderFrame(
            generation=1,
            sequence=0,
            sample_rate=rate,
            dac_time=10.0,
            captured_monotonic=20.0,
            samples=reference,
        ),
    )
    chunks = (
        CapturedChunk(
            sequence=0,
            sample_rate=rate,
            adc_time=10.0,
            current_time=10.0,
            captured_monotonic=20.0,
            overflowed=False,
            samples=microphone,
        ),
    )

    accepted = coordinator.observe_completed_playback(
        render_frames=frames,
        microphone_chunks=chunks,
        input_device="input",
        output_device="output",
        sample_rate=rate,
        filter_length=64,
    )

    assert accepted is True
    assert coordinator.status() == {
        "enabled": True,
        "armed": True,
        "reason": "calibrated",
        "interrupt_capable": False,
    }
    snapshot = coordinator.current(
        sample_rate=rate,
        filter_length=64,
        input_device="input",
        output_device="output",
    )
    assert snapshot is not None
    assert abs(snapshot.delay_samples - delay_samples) <= 1


def test_observation_fails_closed_without_device_identity(
    monkeypatch,
) -> None:
    monkeypatch.setattr(settings, "barge_in_enabled", True)
    coordinator = BargeInCoordinator()

    accepted = coordinator.observe_completed_playback(
        render_frames=(),
        microphone_chunks=(),
        input_device=None,
        output_device="output",
        sample_rate=16000,
        filter_length=512,
    )

    assert accepted is False
    assert coordinator.status()["armed"] is False
    assert (
        coordinator.status()["reason"]
        == "device_identity_unavailable"
    )


class _EnergyVad:
    def is_speech(self, frame: bytes, sample_rate: int) -> bool:
        pcm = np.frombuffer(frame, dtype="<i2").astype(np.float32)
        return float(np.sqrt(np.mean(pcm**2))) > 500.0


def test_residual_evaluator_detects_seeded_near_end_signal(
    monkeypatch,
) -> None:
    from backend.audio.mic import CapturedChunk
    from backend.audio.render_reference import RenderFrame

    monkeypatch.setattr(settings, "barge_in_enabled", True)
    coordinator = BargeInCoordinator(
        vad_factory=lambda: _EnergyVad(),
    )
    assert coordinator.calibrate(
        delay=_delay(),
        cancellation=_cancellation(),
        sample_rate=16000,
        input_device="input",
        output_device="output",
    )

    rate = 16000
    count = rate
    rng = np.random.default_rng(20261223)
    reference = rng.normal(
        0.0,
        0.01,
        count,
    ).astype(np.float32)
    reference = np.convolve(
        reference,
        np.array([0.2, 0.6, 0.2], dtype=np.float32),
        mode="same",
    ).astype(np.float32)

    # Non-periodic, independently generated near-end energy avoids the
    # artificial finite-window correlation produced by pure sine fixtures.
    microphone = rng.normal(
        0.0,
        0.12,
        count,
    ).astype(np.float32)
    microphone = np.convolve(
        microphone,
        np.array(
            [0.08, 0.18, 0.28, 0.18, 0.08],
            dtype=np.float32,
        ),
        mode="same",
    ).astype(np.float32)
    reference.setflags(write=False)
    microphone.setflags(write=False)

    evaluation = coordinator.evaluate_residual_speech(
        render_frames=(
            RenderFrame(
                generation=1,
                sequence=0,
                sample_rate=rate,
                dac_time=10.0,
                captured_monotonic=20.0,
                samples=reference,
            ),
        ),
        microphone_chunks=(
            CapturedChunk(
                sequence=0,
                sample_rate=rate,
                adc_time=10.0,
                current_time=10.0,
                captured_monotonic=20.0,
                overflowed=False,
                samples=microphone,
            ),
        ),
        input_device="input",
        output_device="output",
        sample_rate=rate,
        filter_length=512,
    )

    assert evaluation.candidate is True
    assert evaluation.reason == "residual_speech"
    assert evaluation.voiced_frames >= 5
    assert evaluation.voiced_ratio > 0.10
    assert evaluation.cancellation_reason == "prevalidated_path"


def test_residual_evaluator_fails_closed_without_state(
    monkeypatch,
) -> None:
    monkeypatch.setattr(settings, "barge_in_enabled", True)
    coordinator = BargeInCoordinator(
        vad_factory=lambda: _EnergyVad(),
    )

    evaluation = coordinator.evaluate_residual_speech(
        render_frames=(),
        microphone_chunks=(),
        input_device="input",
        output_device="output",
        sample_rate=16000,
        filter_length=512,
    )

    assert evaluation.candidate is False
    assert evaluation.reason == "echo_path_unavailable"
    assert evaluation.voiced_frames == 0


def test_residual_evaluator_rejects_render_correlated_leakage(
    monkeypatch,
) -> None:
    from backend.audio.mic import CapturedChunk
    from backend.audio.render_reference import RenderFrame

    monkeypatch.setattr(settings, "barge_in_enabled", True)
    coordinator = BargeInCoordinator(
        vad_factory=lambda: _EnergyVad(),
    )
    assert coordinator.calibrate(
        delay=_delay(),
        cancellation=_cancellation(),
        sample_rate=16000,
        input_device="input",
        output_device="output",
    )

    rate = 16000
    count = rate
    delay = _delay().delay_samples
    rng = np.random.default_rng(20261222)
    reference = rng.normal(
        0.0,
        0.08,
        count,
    ).astype(np.float32)
    microphone = np.concatenate(
        (
            np.zeros(delay, dtype=np.float32),
            reference,
        )
    )[:count] * 0.6

    reference.setflags(write=False)
    microphone.setflags(write=False)

    evaluation = coordinator.evaluate_residual_speech(
        render_frames=(
            RenderFrame(
                generation=1,
                sequence=0,
                sample_rate=rate,
                dac_time=10.0,
                captured_monotonic=20.0,
                samples=reference,
            ),
        ),
        microphone_chunks=(
            CapturedChunk(
                sequence=0,
                sample_rate=rate,
                adc_time=10.0,
                current_time=10.0,
                captured_monotonic=20.0,
                overflowed=False,
                samples=microphone,
            ),
        ),
        input_device="input",
        output_device="output",
        sample_rate=rate,
        filter_length=512,
    )

    assert evaluation.candidate is False
    assert evaluation.reason == "render_correlated_leakage"
    assert evaluation.render_correlation > 0.25
    # This fixture deliberately seeds zero coefficients. Fixed-filter mode
    # must not adapt them, so all synthetic leakage remains in the residual
    # and is rejected by its near-perfect render correlation.
    assert evaluation.residual_to_microphone_ratio == pytest.approx(1.0)
