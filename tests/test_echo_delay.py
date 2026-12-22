from __future__ import annotations

import numpy as np
import pytest

from backend.audio.echo_delay import estimate_echo_delay


def _probe(rate: int, seconds: float = 0.8) -> np.ndarray:
    rng = np.random.default_rng(20261216)
    count = int(rate * seconds)
    noise = rng.normal(0.0, 0.18, count).astype(np.float32)

    # Light smoothing makes the synthetic reference more speech-like while
    # remaining deterministic and non-periodic.
    return np.convolve(
        noise,
        np.array([0.2, 0.6, 0.2], dtype=np.float32),
        mode="same",
    ).astype(np.float32)


def test_estimator_recovers_known_echo_delay() -> None:
    rate = 16000
    delay = int(rate * 0.087)
    reference = _probe(rate)
    microphone = np.concatenate(
        (
            np.zeros(delay, dtype=np.float32),
            reference * 0.42,
            np.zeros(300, dtype=np.float32),
        )
    )

    result = estimate_echo_delay(
        reference,
        microphone,
        sample_rate=rate,
        max_delay_ms=200.0,
    )

    assert result.reliable is True
    assert result.reason == "ok"
    assert abs(result.delay_samples - delay) <= 1
    assert result.correlation > 0.95
    assert result.peak_margin > 0.04


def test_estimator_handles_echo_plus_near_end_noise() -> None:
    rate = 16000
    delay = int(rate * 0.121)
    reference = _probe(rate)
    rng = np.random.default_rng(77)
    microphone = rng.normal(
        0.0,
        0.025,
        delay + reference.size + 400,
    ).astype(np.float32)
    microphone[delay : delay + reference.size] += reference * 0.5

    result = estimate_echo_delay(
        reference,
        microphone,
        sample_rate=rate,
        max_delay_ms=220.0,
    )

    assert result.reliable is True
    assert abs(result.delay_samples - delay) <= 1
    assert result.correlation > 0.8


@pytest.mark.parametrize(
    ("reference", "microphone", "reason"),
    [
        (
            np.zeros(4000, dtype=np.float32),
            np.ones(5000, dtype=np.float32) * 0.1,
            "reference_silent",
        ),
        (
            np.tile(
                np.array([-0.1, 0.1], dtype=np.float32),
                2000,
            ),
            np.zeros(5000, dtype=np.float32),
            "microphone_silent",
        ),
    ],
)
def test_estimator_rejects_silent_signals(
    reference: np.ndarray,
    microphone: np.ndarray,
    reason: str,
) -> None:
    result = estimate_echo_delay(
        reference,
        microphone,
        sample_rate=16000,
    )

    assert result.reliable is False
    assert result.reason == reason


def test_estimator_rejects_delay_at_search_boundary() -> None:
    rate = 16000
    reference = _probe(rate)
    microphone = np.concatenate(
        (
            reference * 0.5,
            np.zeros(1000, dtype=np.float32),
        )
    )

    result = estimate_echo_delay(
        reference,
        microphone,
        sample_rate=rate,
        min_delay_ms=0.0,
        max_delay_ms=100.0,
    )

    assert result.reliable is False
    assert result.reason == "search_boundary"


def test_uncorrelated_microphone_is_not_accepted() -> None:
    rate = 16000
    reference = _probe(rate)
    microphone = np.random.default_rng(999).normal(
        0.0,
        0.1,
        reference.size + 3000,
    ).astype(np.float32)

    result = estimate_echo_delay(
        reference,
        microphone,
        sample_rate=rate,
        max_delay_ms=180.0,
    )

    assert result.reliable is False
    assert result.reason in {
        "weak_correlation",
        "ambiguous_peak",
        "search_boundary",
    }


@pytest.mark.parametrize(
    ("reference", "microphone"),
    [
        (
            np.zeros((10, 2), dtype=np.float32),
            np.zeros(100, dtype=np.float32),
        ),
        (
            np.array([0.0, np.nan], dtype=np.float32),
            np.zeros(100, dtype=np.float32),
        ),
    ],
)
def test_invalid_signals_are_rejected(
    reference: np.ndarray,
    microphone: np.ndarray,
) -> None:
    with pytest.raises(ValueError):
        estimate_echo_delay(
            reference,
            microphone,
            sample_rate=16000,
        )
