"""Static safety checks for the standalone native VPIO harness."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (
    ROOT
    / "tools"
    / "vpio_acoustic_harness.c"
).read_text(
    encoding="utf-8",
    errors="strict",
)


def test_native_harness_uses_voice_processing_io() -> None:
    assert "kAudioUnitSubType_VoiceProcessingIO" in SOURCE
    assert "kAUVoiceIOProperty_BypassVoiceProcessing" in SOURCE


def test_native_harness_explicitly_disables_agc() -> None:
    assert "kAUVoiceIOProperty_VoiceProcessingEnableAGC" in SOURCE
    assert "UInt32 agc = 0;" in SOURCE


def test_native_harness_uses_one_unit_for_both_trials() -> None:
    assert SOURCE.count("AudioComponentInstanceNew(") == 1
    assert 'run_trial(\n        &harness,\n        &control,' in SOURCE
    assert 'run_trial(\n        &harness,\n        &doubletalk,' in SOURCE


def test_native_harness_has_no_interruption_operation() -> None:
    assert "player.stop" not in SOURCE
    assert "interrupt_capable: True" not in SOURCE
    assert "interrupt_capable: False" in SOURCE
