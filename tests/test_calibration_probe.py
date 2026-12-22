from __future__ import annotations

import wave

import numpy as np
import pytest

from backend.audio.calibration_probe import (
    PROBE_DURATION_S,
    PROBE_PEAK,
    PROBE_SAMPLE_RATE,
    calibration_probe_samples,
    write_calibration_probe,
)


def test_probe_is_deterministic_bounded_and_non_silent() -> None:
    first = calibration_probe_samples()
    second = calibration_probe_samples()

    assert np.array_equal(first, second)
    assert first.size == int(
        PROBE_SAMPLE_RATE * PROBE_DURATION_S
    )
    assert first.dtype == np.float32
    assert not first.flags.writeable
    assert float(np.max(np.abs(first))) <= PROBE_PEAK + 1e-6
    probe_rms = float(
        np.sqrt(
            np.mean(first.astype(np.float64) ** 2)
        )
    )
    assert probe_rms >= 0.020
    assert probe_rms < PROBE_PEAK
    assert abs(float(np.mean(first))) < 1e-4


def test_probe_wav_is_mono_pcm_with_expected_rate(tmp_path) -> None:
    path = write_calibration_probe(
        tmp_path / "probe.wav"
    )

    with wave.open(str(path), "rb") as handle:
        assert handle.getnchannels() == 1
        assert handle.getsampwidth() == 2
        assert handle.getframerate() == PROBE_SAMPLE_RATE
        assert handle.getnframes() == int(
            PROBE_SAMPLE_RATE * PROBE_DURATION_S
        )


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"sample_rate": 4000}, "sample_rate"),
        ({"duration_s": 0.2}, "duration_s"),
        ({"duration_s": 3.0}, "duration_s"),
        ({"peak": 0.001}, "peak"),
        ({"peak": 0.2}, "peak"),
    ],
)
def test_probe_rejects_unsafe_parameters(
    kwargs,
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        calibration_probe_samples(**kwargs)


def test_distinct_probe_seeds_produce_distinct_wavs(tmp_path) -> None:
    first = write_calibration_probe(
        tmp_path / "first.wav",
        seed=100,
    )
    second = write_calibration_probe(
        tmp_path / "second.wav",
        seed=101,
    )

    assert first.read_bytes() != second.read_bytes()
