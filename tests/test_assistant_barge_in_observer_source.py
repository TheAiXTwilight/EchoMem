from __future__ import annotations

from pathlib import Path


SOURCE = Path(
    "backend/services/assistant.py"
).read_text()


def test_observer_requires_preexisting_validated_path() -> None:
    assert "existing_path = barge_in.current(" in SOURCE
    assert (
        "if observation_enabled and existing_path is not None:"
        in SOURCE
    )
    assert "BargeInObserver(" in SOURCE
    assert "barge_in.evaluate_residual_speech(" in SOURCE


def test_observer_cannot_stop_playback_or_overwrite_path() -> None:
    start = SOURCE.index(
        "        observation_enabled = barge_in.enabled"
    )
    end = SOURCE.index(
        "    async def _go_idle",
        start,
    )
    block = SOURCE[start:end]

    assert "player.stop(" not in block
    assert "if observation_enabled:" in block
    assert "if existing_path is None:" in block
    assert "probe_path = write_calibration_probe(" in block
    assert (
        "barge_in.observe_completed_playback("
        in block
    )
    assert "barge_in_candidate_seen" in block
    assert "await asyncio.sleep(0.60)" in block
