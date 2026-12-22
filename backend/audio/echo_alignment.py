"""Timestamp alignment of render-reference and microphone audio."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import numpy as np

from .mic import CapturedChunk
from .render_reference import RenderFrame


class AlignmentError(RuntimeError):
    """Raised when audio timelines are unsafe for echo cancellation."""


@dataclass(frozen=True, slots=True)
class AlignedAudio:
    """Render reference resampled onto the microphone ADC timeline."""

    sample_rate: int
    start_adc_time: float
    reference: np.ndarray
    microphone: np.ndarray

    @property
    def duration_s(self) -> float:
        return self.microphone.size / float(self.sample_rate)


def align_audio_timelines(
    render_frames: Sequence[RenderFrame],
    microphone_chunks: Sequence[CapturedChunk],
    *,
    max_seconds: float = 4.0,
    continuity_tolerance_ms: float = 15.0,
) -> AlignedAudio:
    """Align exact output samples onto microphone sample timestamps.

    Linear interpolation performs the required sample-rate conversion. Samples
    outside the render interval become zero. Any missing timestamp or timeline
    discontinuity fails closed.
    """
    if max_seconds <= 0.0:
        raise ValueError("max_seconds must be positive")
    if continuity_tolerance_ms < 0.0:
        raise ValueError("continuity_tolerance_ms must be non-negative")
    if not render_frames:
        raise AlignmentError("render_reference_missing")
    if not microphone_chunks:
        raise AlignmentError("microphone_audio_missing")

    render = tuple(render_frames)
    microphone = tuple(microphone_chunks)

    _validate_sequences(
        [frame.sequence for frame in render],
        "render_sequence_discontinuous",
    )
    _validate_sequences(
        [chunk.sequence for chunk in microphone],
        "microphone_sequence_discontinuous",
    )

    render_rates = {int(frame.sample_rate) for frame in render}
    microphone_rates = {
        int(chunk.sample_rate) for chunk in microphone
    }
    if len(render_rates) != 1:
        raise AlignmentError("render_sample_rate_changed")
    if len(microphone_rates) != 1:
        raise AlignmentError("microphone_sample_rate_changed")

    render_rate = next(iter(render_rates))
    microphone_rate = next(iter(microphone_rates))
    if render_rate < 1 or microphone_rate < 1:
        raise AlignmentError("invalid_sample_rate")

    if any(chunk.adc_time is None for chunk in microphone):
        raise AlignmentError("microphone_timestamp_missing")
    if any(chunk.overflowed for chunk in microphone):
        raise AlignmentError("microphone_overflow")

    tolerance_s = continuity_tolerance_ms / 1000.0
    _validate_timing(
        [
            (
                float(frame.dac_time),
                frame.samples.size,
                frame.sample_rate,
            )
            for frame in render
        ],
        tolerance_s,
        "render_timing_discontinuous",
    )
    _validate_timing(
        [
            (
                float(chunk.adc_time),
                chunk.samples.size,
                chunk.sample_rate,
            )
            for chunk in microphone
        ],
        tolerance_s,
        "microphone_timing_discontinuous",
    )

    render_times, render_pcm = _expand_render(render)
    mic_times, mic_pcm = _expand_microphone(microphone)

    keep = max(1, int(round(max_seconds * microphone_rate)))
    if mic_pcm.size > keep:
        mic_pcm = mic_pcm[-keep:]
        mic_times = mic_times[-keep:]

    if mic_pcm.size < 32:
        raise AlignmentError("insufficient_microphone_audio")

    aligned_reference = np.interp(
        mic_times,
        render_times,
        render_pcm,
        left=0.0,
        right=0.0,
    ).astype(np.float32)

    if not np.any(np.abs(aligned_reference) > 1e-6):
        raise AlignmentError("no_render_microphone_overlap")

    aligned_reference.setflags(write=False)
    microphone_copy = np.array(
        mic_pcm,
        dtype=np.float32,
        copy=True,
    )
    microphone_copy.setflags(write=False)

    return AlignedAudio(
        sample_rate=microphone_rate,
        start_adc_time=float(mic_times[0]),
        reference=aligned_reference,
        microphone=microphone_copy,
    )


def _validate_sequences(
    sequences: list[int],
    reason: str,
) -> None:
    if any(
        right != left + 1
        for left, right in zip(sequences, sequences[1:])
    ):
        raise AlignmentError(reason)


def _validate_timing(
    entries: list[tuple[float, int, int]],
    tolerance_s: float,
    reason: str,
) -> None:
    for index, (start, count, rate) in enumerate(entries):
        if not np.isfinite(start):
            raise AlignmentError(reason)
        if count < 1 or rate < 1:
            raise AlignmentError(reason)
        if index == 0:
            continue
        previous_start, previous_count, previous_rate = entries[index - 1]
        expected = previous_start + previous_count / float(previous_rate)
        gap_s = start - expected
        if abs(gap_s) > tolerance_s:
            raise AlignmentError(
                f"{reason}:{gap_s * 1000.0:.3f}ms"
            )


def _expand_render(
    frames: tuple[RenderFrame, ...],
) -> tuple[np.ndarray, np.ndarray]:
    times = []
    samples = []
    for frame in frames:
        offsets = (
            np.arange(frame.samples.size, dtype=np.float64)
            / frame.sample_rate
        )
        times.append(frame.dac_time + offsets)
        samples.append(frame.samples)
    return np.concatenate(times), np.concatenate(samples)


def _expand_microphone(
    chunks: tuple[CapturedChunk, ...],
) -> tuple[np.ndarray, np.ndarray]:
    times = []
    samples = []
    for chunk in chunks:
        offsets = (
            np.arange(chunk.samples.size, dtype=np.float64)
            / chunk.sample_rate
        )
        times.append(float(chunk.adc_time) + offsets)
        samples.append(chunk.samples)
    return np.concatenate(times), np.concatenate(samples)
