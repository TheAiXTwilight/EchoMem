from __future__ import annotations

import numpy as np
import pytest

from backend.audio.echo_alignment import (
    AlignmentError,
    align_audio_timelines,
)
from backend.audio.mic import CapturedChunk
from backend.audio.render_reference import RenderFrame


def _render(
    sequence: int,
    start: float,
    samples: np.ndarray,
    rate: int = 24000,
) -> RenderFrame:
    pcm = np.asarray(samples, dtype=np.float32)
    pcm.setflags(write=False)
    return RenderFrame(
        generation=1,
        sequence=sequence,
        sample_rate=rate,
        dac_time=start,
        captured_monotonic=start + 100.0,
        samples=pcm,
    )


def _mic(
    sequence: int,
    start: float | None,
    samples: np.ndarray,
    rate: int = 16000,
    overflowed: bool = False,
) -> CapturedChunk:
    pcm = np.asarray(samples, dtype=np.float32)
    pcm.setflags(write=False)
    return CapturedChunk(
        sequence=sequence,
        sample_rate=rate,
        adc_time=start,
        current_time=None if start is None else start + 0.01,
        captured_monotonic=200.0,
        overflowed=overflowed,
        samples=pcm,
    )


def test_alignment_resamples_reference_onto_adc_timeline() -> None:
    render_pcm = np.linspace(-0.5, 0.5, 2400, dtype=np.float32)
    render = (
        _render(0, 10.0, render_pcm[:1200]),
        _render(1, 10.05, render_pcm[1200:]),
    )
    microphone = (
        _mic(7, 9.98, np.zeros(1600, dtype=np.float32)),
        _mic(8, 10.08, np.zeros(1600, dtype=np.float32)),
    )

    aligned = align_audio_timelines(render, microphone)

    assert aligned.sample_rate == 16000
    assert aligned.start_adc_time == 9.98
    assert aligned.reference.shape == aligned.microphone.shape
    assert np.max(np.abs(aligned.reference)) > 0.1
    assert not aligned.reference.flags.writeable
    assert not aligned.microphone.flags.writeable


@pytest.mark.parametrize(
    ("render", "microphone", "reason"),
    [
        (
            (
                _render(0, 1.0, np.ones(240, dtype=np.float32)),
                _render(2, 1.01, np.ones(240, dtype=np.float32)),
            ),
            (_mic(0, 1.0, np.ones(160, dtype=np.float32)),),
            "render_sequence_discontinuous",
        ),
        (
            (_render(0, 1.0, np.ones(240, dtype=np.float32)),),
            (_mic(0, None, np.ones(160, dtype=np.float32)),),
            "microphone_timestamp_missing",
        ),
        (
            (_render(0, 1.0, np.ones(240, dtype=np.float32)),),
            (
                _mic(
                    0,
                    1.0,
                    np.ones(160, dtype=np.float32),
                    overflowed=True,
                ),
            ),
            "microphone_overflow",
        ),
    ],
)
def test_alignment_rejects_unsafe_metadata(
    render,
    microphone,
    reason: str,
) -> None:
    with pytest.raises(AlignmentError, match=reason):
        align_audio_timelines(render, microphone)


def test_alignment_rejects_timing_gap() -> None:
    render = (
        _render(0, 1.0, np.ones(240, dtype=np.float32)),
        _render(1, 1.05, np.ones(240, dtype=np.float32)),
    )
    microphone = (
        _mic(0, 1.0, np.ones(1600, dtype=np.float32)),
    )

    with pytest.raises(
        AlignmentError,
        match="render_timing_discontinuous",
    ):
        align_audio_timelines(render, microphone)


def test_alignment_rejects_nonoverlapping_timelines() -> None:
    render = (
        _render(0, 1.0, np.ones(240, dtype=np.float32)),
    )
    microphone = (
        _mic(0, 5.0, np.ones(1600, dtype=np.float32)),
    )

    with pytest.raises(
        AlignmentError,
        match="no_render_microphone_overlap",
    ):
        align_audio_timelines(render, microphone)


def test_alignment_reports_content_free_timing_gap() -> None:
    render = (
        _render(0, 1.0, np.ones(240, dtype=np.float32)),
        _render(1, 1.05, np.ones(240, dtype=np.float32)),
    )
    microphone = (
        _mic(0, 1.0, np.ones(1600, dtype=np.float32)),
    )

    with pytest.raises(
        AlignmentError,
        match=r"render_timing_discontinuous:40\.000ms",
    ):
        align_audio_timelines(render, microphone)


def test_alignment_accepts_measured_coreaudio_timestamp_jitter() -> None:
    # Two 10 ms render blocks with the physically observed 12.917 ms
    # timestamp discrepancy. Sequences remain contiguous and PortAudio
    # reported no underflow or callback error.
    first = np.linspace(
        -0.2,
        0.2,
        240,
        dtype=np.float32,
    )
    second = np.linspace(
        0.2,
        -0.2,
        240,
        dtype=np.float32,
    )
    render = (
        _render(0, 1.0, first),
        _render(
            1,
            1.0 + 0.010 + 0.012917,
            second,
        ),
    )
    microphone = (
        _mic(
            0,
            0.99,
            np.ones(1600, dtype=np.float32) * 0.01,
        ),
    )

    aligned = align_audio_timelines(
        render,
        microphone,
    )

    assert aligned.sample_rate == 16000
    assert aligned.reference.shape == aligned.microphone.shape
    assert np.max(np.abs(aligned.reference)) > 0.05
