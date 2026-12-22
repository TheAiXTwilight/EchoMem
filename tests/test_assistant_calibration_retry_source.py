from __future__ import annotations

from pathlib import Path


SOURCE = Path(
    "backend/services/assistant.py"
).read_text()


def test_calibration_retry_is_bounded_and_uses_distinct_seed() -> None:
    assert (
        "settings.barge_in_calibration_attempts"
        in SOURCE
    )
    assert "min(" in SOURCE
    assert "for attempt in range(attempts):" in SOURCE
    assert "seed=PROBE_SEED + attempt" in SOURCE
    assert "if calibration_accepted:" in SOURCE
    assert "break" in SOURCE


def test_calibration_retry_cannot_interrupt_playback() -> None:
    start = SOURCE.index(
        "for attempt in range(attempts):"
    )
    end = SOURCE.index(
        "# Keep only audio belonging to the actual TTS interval.",
        start,
    )
    block = SOURCE[start:end]

    assert "player.stop(" not in block
    assert "await player.play(probe_path)" in block
