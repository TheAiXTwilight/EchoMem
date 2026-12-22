from __future__ import annotations

from pathlib import Path


SOURCE = Path(
    "backend/services/assistant.py"
).read_text()


def test_dedicated_probe_precedes_tts_playback_observation() -> None:
    probe = SOURCE.index(
        "probe_path = write_calibration_probe("
    )
    calibration = SOURCE.index(
        "barge_in.observe_completed_playback(",
        probe,
    )
    actual_playback = SOURCE.index(
        "playback_task = asyncio.create_task(",
        calibration,
    )

    assert probe < calibration < actual_playback
    assert "tempfile.TemporaryDirectory()" in SOURCE
    assert 'f"aec-calibration-{attempt}.wav"' in SOURCE
    assert "seed=PROBE_SEED + attempt" in SOURCE


def test_tts_never_replaces_existing_calibrated_path() -> None:
    actual_playback = SOURCE.index(
        "playback_task = asyncio.create_task("
    )
    playback_exception = SOURCE.index(
        "        except Exception as exc:",
        actual_playback,
    )
    post_playback = SOURCE[
        actual_playback:playback_exception
    ]

    assert (
        "barge_in.observe_completed_playback("
        not in post_playback
    )
    assert "player.stop(" not in post_playback
    assert (
        "barge_in.evaluate_residual_speech("
        in post_playback
    )
