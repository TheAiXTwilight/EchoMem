from __future__ import annotations

from pathlib import Path


SOURCE = Path(
    "backend/services/assistant.py"
).read_text()


def test_observation_calibration_is_feature_gated() -> None:
    assert (
        "observation_enabled = barge_in.enabled"
        in SOURCE
    )
    assert (
        "if observation_enabled:"
        in SOURCE
    )
    assert (
        "barge_in.observe_completed_playback("
        in SOURCE
    )
    assert (
        "settings.barge_in_filter_length"
        in SOURCE
    )


def test_observation_integration_cannot_interrupt_playback() -> None:
    observation_start = SOURCE.index(
        "observation_enabled = barge_in.enabled"
    )
    observation_end = SOURCE.index(
        "        except Exception as exc:",
        observation_start,
    )
    observation_block = SOURCE[
        observation_start:observation_end
    ]

    assert "player.stop(" not in observation_block
    assert "barge_in.monitor" not in observation_block
    assert "BargeInObserver(" in observation_block
    assert (
        "barge_in.evaluate_residual_speech("
        in observation_block
    )
    assert (
        "playback_task = asyncio.create_task("
        in observation_block
    )
    assert (
        "observer_task = asyncio.create_task("
        in observation_block
    )
