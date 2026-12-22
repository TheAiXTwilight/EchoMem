from __future__ import annotations

import numpy as np
import pytest

from backend.audio.echo_cancel import cancel_echo_nlms


def _signals(
    *,
    count: int = 16000,
    delay: int = 96,
    near_end: np.ndarray | None = None,
):
    rng = np.random.default_rng(20261216)
    raw = rng.normal(0.0, 0.16, count).astype(np.float32)
    reference = np.convolve(
        raw,
        np.array([0.2, 0.6, 0.2], dtype=np.float32),
        mode="same",
    ).astype(np.float32)

    delayed = np.concatenate(
        (np.zeros(delay, dtype=np.float32), reference)
    )[:count]
    echo = np.convolve(
        delayed,
        np.array([0.58, -0.18, 0.09, 0.04], dtype=np.float32),
        mode="full",
    )[:count].astype(np.float32)

    microphone = echo.copy()
    if near_end is not None:
        microphone += near_end
    return reference, microphone


def test_nlms_cancels_synthetic_echo() -> None:
    delay = 96
    reference, microphone = _signals(delay=delay)

    result = cancel_echo_nlms(
        reference,
        microphone,
        delay_samples=delay,
        filter_length=64,
    )

    assert result.reliable is True
    assert result.reason == "ok"
    assert result.echo_reduction_db > 12.0
    assert result.adaptation_updates > 1000
    assert result.residual.shape == microphone.shape
    assert not result.residual.flags.writeable


def test_nlms_preserves_unrelated_near_end_signal() -> None:
    count = 16000
    timeline = np.arange(count, dtype=np.float32) / 16000.0
    near_end = (
        0.035 * np.sin(2.0 * np.pi * 173.0 * timeline)
    ).astype(np.float32)
    reference, microphone = _signals(
        count=count,
        delay=80,
        near_end=near_end,
    )

    result = cancel_echo_nlms(
        reference,
        microphone,
        delay_samples=80,
        filter_length=64,
        minimum_reduction_db=3.0,
    )

    tail = slice(3000, None)
    correlation = float(np.corrcoef(
        result.residual[tail],
        near_end[tail],
    )[0, 1])

    assert result.reliable is True
    assert correlation > 0.85


def test_wrong_delay_fails_quality_gate() -> None:
    reference, microphone = _signals(delay=120)

    result = cancel_echo_nlms(
        reference,
        microphone,
        delay_samples=0,
        filter_length=32,
        minimum_reduction_db=20.0,
    )

    assert result.reliable is False
    assert result.reason == "insufficient_echo_reduction"


def test_short_signal_returns_unchanged_fail_closed_result() -> None:
    reference = np.ones(100, dtype=np.float32)
    microphone = np.ones(100, dtype=np.float32) * 0.2

    result = cancel_echo_nlms(
        reference,
        microphone,
        delay_samples=20,
        filter_length=64,
    )

    assert result.reliable is False
    assert result.reason == "insufficient_samples"
    assert np.array_equal(result.residual, microphone)


@pytest.mark.parametrize(
    ("reference", "microphone"),
    [
        (
            np.zeros((10, 2), dtype=np.float32),
            np.zeros(10, dtype=np.float32),
        ),
        (
            np.zeros(10, dtype=np.float32),
            np.array([0.0] * 9 + [np.nan], dtype=np.float32),
        ),
        (
            np.zeros(10, dtype=np.float32),
            np.zeros(11, dtype=np.float32),
        ),
    ],
)
def test_invalid_inputs_are_rejected(
    reference: np.ndarray,
    microphone: np.ndarray,
) -> None:
    with pytest.raises(ValueError):
        cancel_echo_nlms(
            reference,
            microphone,
            delay_samples=0,
        )


def test_double_talk_freezes_adaptation_and_preserves_strong_near_end() -> None:
    rate = 16000
    count = rate * 2
    delay = 96

    timeline = np.arange(count, dtype=np.float32) / rate
    near_end = np.zeros(count, dtype=np.float32)
    burst = slice(int(0.75 * rate), int(1.35 * rate))
    near_end[burst] = (
        0.12
        * np.sin(
            2.0
            * np.pi
            * 181.0
            * timeline[burst]
        )
    ).astype(np.float32)

    reference, microphone = _signals(
        count=count,
        delay=delay,
        near_end=near_end,
    )

    result = cancel_echo_nlms(
        reference,
        microphone,
        delay_samples=delay,
        filter_length=64,
        step_size=0.15,
        minimum_reduction_db=1.0,
    )

    correlation = float(np.corrcoef(
        result.residual[burst],
        near_end[burst],
    )[0, 1])

    assert result.frozen_samples > 0
    assert result.adaptation_updates > 2000
    assert correlation > 0.90
    assert np.isfinite(result.residual).all()


def test_double_talk_protection_does_not_block_echo_only_convergence() -> None:
    delay = 96
    reference, microphone = _signals(
        count=24000,
        delay=delay,
    )

    result = cancel_echo_nlms(
        reference,
        microphone,
        delay_samples=delay,
        filter_length=64,
        step_size=0.15,
    )

    assert result.reliable is True
    assert result.reason == "ok"
    assert result.echo_reduction_db > 12.0
    assert result.adaptation_updates > 10000


def test_quiet_lead_in_does_not_consume_adaptation_warmup() -> None:
    rate = 16000
    lead = int(rate * 0.40)
    active_count = int(rate * 1.5)
    delay = 96

    rng = np.random.default_rng(20261218)
    active = rng.normal(
        0.0,
        0.12,
        active_count,
    ).astype(np.float32)
    active = np.convolve(
        active,
        np.array([0.2, 0.6, 0.2], dtype=np.float32),
        mode="same",
    ).astype(np.float32)

    reference = np.concatenate(
        (
            np.zeros(lead, dtype=np.float32),
            active,
        )
    )

    delayed = np.concatenate(
        (
            np.zeros(delay, dtype=np.float32),
            reference,
        )
    )[: reference.size]

    microphone = np.convolve(
        delayed,
        np.array(
            [0.58, -0.18, 0.09, 0.04],
            dtype=np.float32,
        ),
        mode="full",
    )[: reference.size].astype(np.float32)

    result = cancel_echo_nlms(
        reference,
        microphone,
        delay_samples=delay,
        filter_length=64,
        step_size=0.15,
        minimum_reduction_db=6.0,
    )

    assert result.adaptation_updates > 2048
    assert result.reliable is True
    assert result.reason == "ok"
    assert result.echo_reduction_db > 10.0


def test_validated_echo_path_can_seed_later_double_talk_pass() -> None:
    rate = 16000
    count = rate * 2
    delay = 96

    # First pass: echo-only calibration.
    reference, calibration_mic = _signals(
        count=count,
        delay=delay,
    )
    calibration = cancel_echo_nlms(
        reference,
        calibration_mic,
        delay_samples=delay,
        filter_length=64,
        step_size=0.15,
        minimum_reduction_db=6.0,
    )

    assert calibration.reliable is True
    assert calibration.echo_reduction_db > 12.0
    assert calibration.filter_weights.shape == (64,)
    assert not calibration.filter_weights.flags.writeable

    # Second pass: same echo path plus strong near-end speech-like signal.
    timeline = np.arange(count, dtype=np.float32) / rate
    near_end = np.zeros(count, dtype=np.float32)
    burst = slice(int(0.35 * rate), int(1.45 * rate))
    near_end[burst] = (
        0.11
        * np.sin(
            2.0 * np.pi * 181.0 * timeline[burst]
        )
        + 0.055
        * np.sin(
            2.0 * np.pi * 263.0 * timeline[burst]
        )
    ).astype(np.float32)

    _, double_talk_mic = _signals(
        count=count,
        delay=delay,
        near_end=near_end,
    )
    double_talk = cancel_echo_nlms(
        reference,
        double_talk_mic,
        delay_samples=delay,
        filter_length=64,
        step_size=0.15,
        minimum_reduction_db=0.0,
        initial_weights=calibration.filter_weights,
    )

    correlation = float(np.corrcoef(
        double_talk.residual[burst],
        near_end[burst],
    )[0, 1])

    assert double_talk.frozen_samples > 0
    assert correlation > 0.92
    assert np.isfinite(double_talk.residual).all()
    assert double_talk.filter_weights.shape == (64,)


def test_invalid_initial_echo_path_is_rejected() -> None:
    reference, microphone = _signals(
        count=4000,
        delay=80,
    )

    with pytest.raises(
        ValueError,
        match="initial_weights must match filter_length",
    ):
        cancel_echo_nlms(
            reference,
            microphone,
            delay_samples=80,
            filter_length=64,
            initial_weights=np.zeros(
                32,
                dtype=np.float32,
            ),
        )

    invalid = np.zeros(64, dtype=np.float32)
    invalid[5] = np.nan

    with pytest.raises(
        ValueError,
        match="initial_weights must contain only finite",
    ):
        cancel_echo_nlms(
            reference,
            microphone,
            delay_samples=80,
            filter_length=64,
            initial_weights=invalid,
        )


def test_prevalidated_path_does_not_use_double_talk_energy_reduction_gate() -> None:
    rate = 16000
    count = rate * 2
    delay = 96

    reference, calibration_mic = _signals(
        count=count,
        delay=delay,
    )
    calibration = cancel_echo_nlms(
        reference,
        calibration_mic,
        delay_samples=delay,
        filter_length=64,
        step_size=0.15,
        minimum_reduction_db=6.0,
    )
    assert calibration.reliable is True

    timeline = np.arange(count, dtype=np.float32) / rate
    near_end = (
        0.14 * np.sin(2.0 * np.pi * 181.0 * timeline)
        + 0.07 * np.sin(2.0 * np.pi * 263.0 * timeline)
    ).astype(np.float32)

    _, double_talk_mic = _signals(
        count=count,
        delay=delay,
        near_end=near_end,
    )
    result = cancel_echo_nlms(
        reference,
        double_talk_mic,
        delay_samples=delay,
        filter_length=64,
        step_size=0.15,
        minimum_reduction_db=None,
        initial_weights=calibration.filter_weights,
    )

    correlation = float(np.corrcoef(
        result.residual[4000:],
        near_end[4000:],
    )[0, 1])

    assert result.reliable is True
    assert result.reason == "prevalidated_path"
    assert result.frozen_samples > 0
    assert correlation > 0.90
    assert np.isfinite(result.residual).all()


def test_unseeded_prevalidated_mode_is_rejected() -> None:
    reference, microphone = _signals(
        count=4000,
        delay=80,
    )

    with pytest.raises(
        ValueError,
        match="prevalidated mode requires initial_weights",
    ):
        cancel_echo_nlms(
            reference,
            microphone,
            delay_samples=80,
            filter_length=64,
            minimum_reduction_db=None,
        )


def test_fixed_filter_mode_preserves_validated_coefficients() -> None:
    rate = 16000
    count = rate
    delay = 96

    reference, calibration_mic = _signals(
        count=count,
        delay=delay,
    )
    calibration = cancel_echo_nlms(
        reference,
        calibration_mic,
        delay_samples=delay,
        filter_length=64,
        step_size=0.15,
        minimum_reduction_db=6.0,
    )
    assert calibration.reliable is True

    timeline = np.arange(count, dtype=np.float32) / rate
    near_end = (
        0.11 * np.sin(2.0 * np.pi * 181.0 * timeline)
    ).astype(np.float32)
    _, double_talk_mic = _signals(
        count=count,
        delay=delay,
        near_end=near_end,
    )

    fixed = cancel_echo_nlms(
        reference,
        double_talk_mic,
        delay_samples=delay,
        filter_length=64,
        minimum_reduction_db=None,
        initial_weights=calibration.filter_weights,
        adaptation_enabled=False,
    )

    assert fixed.reliable is True
    assert fixed.reason == "prevalidated_path"
    assert fixed.adaptation_updates == 0
    assert fixed.frozen_samples == count
    assert np.array_equal(
        fixed.filter_weights,
        calibration.filter_weights,
    )


def test_fixed_filter_mode_requires_seeded_coefficients() -> None:
    reference, microphone = _signals(
        count=4000,
        delay=80,
    )

    with pytest.raises(
        ValueError,
        match="fixed-filter mode requires initial_weights",
    ):
        cancel_echo_nlms(
            reference,
            microphone,
            delay_samples=80,
            filter_length=64,
            adaptation_enabled=False,
        )
