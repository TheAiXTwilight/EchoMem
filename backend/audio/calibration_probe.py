"""Deterministic non-speech acoustic calibration signal."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np


PROBE_SAMPLE_RATE = 24000
PROBE_DURATION_S = 1.3
PROBE_PEAK = 0.070
PROBE_SEED = 20261221


def calibration_probe_samples(
    *,
    sample_rate: int = PROBE_SAMPLE_RATE,
    duration_s: float = PROBE_DURATION_S,
    peak: float = PROBE_PEAK,
    seed: int = PROBE_SEED,
) -> np.ndarray:
    """Return a bounded deterministic broadband calibration signal."""
    rate = int(sample_rate)
    if rate < 8000:
        raise ValueError("sample_rate must be at least 8000")
    if not 0.5 <= float(duration_s) <= 2.0:
        raise ValueError("duration_s must be between 0.5 and 2.0")
    if not 0.005 <= float(peak) <= 0.08:
        raise ValueError("peak must be between 0.005 and 0.08")

    count = int(round(rate * float(duration_s)))
    rng = np.random.default_rng(int(seed))
    bipolar = rng.choice(
        np.array([-1.0, 1.0], dtype=np.float64),
        size=count,
    )

    # A deterministic bipolar sequence has a lower crest factor than Gaussian
    # noise, providing more correlation energy at the same strictly bounded
    # peak. Mild colouring avoids harsh full-band white noise while remaining
    # non-speech and non-periodic.
    kernel = np.array(
        [0.12, 0.26, 0.24, 0.26, 0.12],
        dtype=np.float64,
    )
    signal = np.convolve(bipolar, kernel, mode="same")

    signal -= float(np.mean(signal))
    maximum = float(np.max(np.abs(signal)))
    if maximum <= 1e-12:
        raise RuntimeError("calibration signal generation failed")
    signal *= float(peak) / maximum

    fade = min(int(round(rate * 0.04)), count // 2)
    if fade:
        ramp = np.linspace(0.0, 1.0, fade, dtype=np.float64)
        signal[:fade] *= ramp
        signal[-fade:] *= ramp[::-1]

    result = signal.astype(np.float32)
    result.setflags(write=False)
    return result


def write_calibration_probe(
    path: Path,
    *,
    sample_rate: int = PROBE_SAMPLE_RATE,
    seed: int = PROBE_SEED,
) -> Path:
    """Write the deterministic signal to a temporary mono PCM WAV."""
    target = Path(path)
    samples = calibration_probe_samples(
        sample_rate=sample_rate,
        seed=seed,
    )
    pcm = (
        np.clip(samples, -1.0, 1.0) * 32767.0
    ).astype("<i2")

    target.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(target), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(int(sample_rate))
        handle.writeframes(pcm.tobytes())
    return target
