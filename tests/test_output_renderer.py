from __future__ import annotations

import numpy as np
import pytest

from backend.audio.output_renderer import OutputBlockRenderer
from backend.audio.render_reference import RenderReferenceBuffer


def test_renderer_fills_sequential_blocks_and_zero_pads_final_block() -> None:
    reference = RenderReferenceBuffer()
    renderer = OutputBlockRenderer(
        np.array([0.1, 0.2, 0.3, 0.4, 0.5], dtype=np.float32),
        24000,
        reference,
        clock=lambda: 50.0,
    )

    first = np.empty((3, 1), dtype=np.float32)
    first_result = renderer.render(first, dac_time=10.0)

    second = np.empty((3, 1), dtype=np.float32)
    second_result = renderer.render(second, dac_time=10.000125)

    assert np.allclose(first[:, 0], [0.1, 0.2, 0.3])
    assert np.allclose(second[:, 0], [0.4, 0.5, 0.0])
    assert first_result.written_samples == 3
    assert first_result.complete is False
    assert second_result.written_samples == 2
    assert second_result.complete is True
    assert renderer.complete is True
    assert renderer.offset == 5

    frames = reference.snapshot(renderer.generation)
    assert len(frames) == 2
    assert np.allclose(frames[0].samples, first[:, 0])
    assert np.allclose(frames[1].samples, second[:, 0])
    assert frames[0].dac_time == 10.0
    assert frames[0].captured_monotonic == 50.0


def test_reference_owns_copy_not_mutable_output_block() -> None:
    reference = RenderReferenceBuffer()
    renderer = OutputBlockRenderer(
        np.array([0.25, -0.25], dtype=np.float32),
        24000,
        reference,
    )
    output = np.empty(2, dtype=np.float32)

    renderer.render(output, dac_time=1.0)
    output[:] = 0.9

    frame = reference.snapshot(renderer.generation)[0]
    assert np.allclose(frame.samples, [0.25, -0.25])
    assert not frame.samples.flags.writeable


def test_invalidation_clears_reference_and_rejects_later_blocks() -> None:
    reference = RenderReferenceBuffer()
    renderer = OutputBlockRenderer(
        np.ones(8, dtype=np.float32),
        24000,
        reference,
    )
    output = np.empty(4, dtype=np.float32)

    assert renderer.render(
        output,
        dac_time=1.0,
    ).reference_accepted is True

    renderer.invalidate()

    result = renderer.render(output, dac_time=2.0)
    assert result.reference_accepted is False
    assert reference.snapshot() == ()
    assert reference.continuous is False


def test_stale_renderer_cannot_write_into_new_generation() -> None:
    reference = RenderReferenceBuffer()
    stale = OutputBlockRenderer(
        np.ones(4, dtype=np.float32),
        24000,
        reference,
    )
    current = OutputBlockRenderer(
        np.zeros(4, dtype=np.float32),
        24000,
        reference,
    )

    stale_output = np.empty(4, dtype=np.float32)
    result = stale.render(stale_output, dac_time=1.0)

    assert result.reference_accepted is False
    assert reference.snapshot(current.generation) == ()


@pytest.mark.parametrize(
    "samples",
    [
        np.zeros((2, 2), dtype=np.float32),
        np.array([np.nan], dtype=np.float32),
    ],
)
def test_renderer_rejects_invalid_source(samples: np.ndarray) -> None:
    with pytest.raises(ValueError):
        OutputBlockRenderer(
            samples,
            24000,
            RenderReferenceBuffer(),
        )


@pytest.mark.parametrize(
    "output",
    [
        np.empty((2, 2), dtype=np.float32),
        np.empty(2, dtype=np.float64),
    ],
)
def test_renderer_rejects_invalid_output_block(output: np.ndarray) -> None:
    renderer = OutputBlockRenderer(
        np.zeros(4, dtype=np.float32),
        24000,
        RenderReferenceBuffer(),
    )

    with pytest.raises(ValueError):
        renderer.render(output, dac_time=1.0)


def test_nonfinite_dac_time_invalidates_reference() -> None:
    reference = RenderReferenceBuffer()
    renderer = OutputBlockRenderer(
        np.ones(4, dtype=np.float32),
        24000,
        reference,
    )

    with pytest.raises(ValueError):
        renderer.render(
            np.empty(4, dtype=np.float32),
            dac_time=float("nan"),
        )

    assert reference.continuous is False
    assert reference.snapshot() == ()
