from __future__ import annotations

import numpy as np
import pytest

from backend.audio.render_reference import RenderReferenceBuffer


def test_reference_is_bounded_and_owns_immutable_samples() -> None:
    reference = RenderReferenceBuffer(max_frames=2)
    generation = reference.begin()

    original = np.array([0.1, -0.2], dtype=np.float32)
    assert reference.append(
        original,
        sample_rate=24000,
        dac_time=10.0,
        captured_monotonic=20.0,
        generation=generation,
    )
    original[:] = 0.9

    for index in (1, 2):
        assert reference.append(
            np.array([float(index)], dtype=np.float32),
            sample_rate=24000,
            dac_time=10.1 + index,
            captured_monotonic=20.1 + index,
            generation=generation,
        )

    frames = reference.snapshot()
    assert len(frames) == 2
    assert [frame.sequence for frame in frames] == [1, 2]
    assert frames[0].samples.tolist() == [1.0]
    assert not frames[0].samples.flags.writeable
    with pytest.raises(ValueError):
        frames[0].samples[0] = 7.0


def test_new_generation_discards_stale_frames_and_rejects_old_writer() -> None:
    reference = RenderReferenceBuffer()
    first = reference.begin()
    assert reference.append(
        np.zeros(4, dtype=np.float32),
        sample_rate=24000,
        dac_time=1.0,
        captured_monotonic=2.0,
        generation=first,
    )

    second = reference.begin()
    assert second == first + 1
    assert reference.snapshot() == ()
    assert not reference.append(
        np.zeros(4, dtype=np.float32),
        sample_rate=24000,
        dac_time=3.0,
        captured_monotonic=4.0,
        generation=first,
    )


def test_invalidation_clears_reference_and_fails_closed() -> None:
    reference = RenderReferenceBuffer()
    generation = reference.begin()
    assert reference.append(
        np.zeros(4, dtype=np.float32),
        sample_rate=24000,
        dac_time=1.0,
        captured_monotonic=2.0,
        generation=generation,
    )

    reference.invalidate()

    assert reference.snapshot() == ()
    assert reference.status() == {
        "generation": generation,
        "frames": 0,
        "continuous": False,
    }
    assert not reference.append(
        np.zeros(4, dtype=np.float32),
        sample_rate=24000,
        dac_time=3.0,
        captured_monotonic=4.0,
        generation=generation,
    )


@pytest.mark.parametrize(
    ("samples", "sample_rate", "dac_time"),
    [
        (np.zeros((2, 2), dtype=np.float32), 24000, 1.0),
        (np.array([np.nan], dtype=np.float32), 24000, 1.0),
        (np.zeros(2, dtype=np.float32), 0, 1.0),
        (np.zeros(2, dtype=np.float32), 24000, float("nan")),
    ],
)
def test_invalid_reference_frames_are_rejected(
    samples: np.ndarray,
    sample_rate: int,
    dac_time: float,
) -> None:
    reference = RenderReferenceBuffer()
    generation = reference.begin()

    with pytest.raises(ValueError):
        reference.append(
            samples,
            sample_rate=sample_rate,
            dac_time=dac_time,
            captured_monotonic=2.0,
            generation=generation,
        )
