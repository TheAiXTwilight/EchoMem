from __future__ import annotations

from backend.audio.barge_in import BargeInCoordinator
from backend.core.config import settings


def test_completed_observation_preserves_allowlisted_alignment_reason(
    monkeypatch,
) -> None:
    monkeypatch.setattr(settings, "barge_in_enabled", True)
    coordinator = BargeInCoordinator()

    accepted = coordinator.observe_completed_playback(
        render_frames=(),
        microphone_chunks=(),
        input_device="input",
        output_device="output",
        sample_rate=16000,
        filter_length=512,
    )

    assert accepted is False
    assert coordinator.status()["armed"] is False
    assert (
        coordinator.status()["reason"]
        == "alignment_render_reference_missing"
    )
