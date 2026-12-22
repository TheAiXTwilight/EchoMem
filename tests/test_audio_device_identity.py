from __future__ import annotations

from backend.audio import mic as mic_module
from backend.audio import player as player_module


class FakeDefaults:
    device = [3, 7]


class FakeSoundDevice:
    default = FakeDefaults()

    def query_devices(self, device=None, kind=None):
        if device == 3:
            return {
                "hostapi": 0,
                "max_input_channels": 1,
                "max_output_channels": 0,
            }
        if device == 7:
            return {
                "hostapi": 0,
                "max_input_channels": 0,
                "max_output_channels": 2,
            }
        raise RuntimeError("unknown device")


def test_default_input_identity_is_content_free(monkeypatch) -> None:
    monkeypatch.setattr(
        mic_module,
        "sd",
        FakeSoundDevice(),
    )
    microphone = mic_module.Microphone(device=None)

    assert (
        microphone.input_device_identity()
        == "portaudio:0:input:3"
    )


def test_configured_input_identity_uses_resolved_index(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        mic_module,
        "sd",
        FakeSoundDevice(),
    )
    microphone = mic_module.Microphone(device="3")

    assert (
        microphone.input_device_identity()
        == "portaudio:0:input:3"
    )


def test_output_identity_tracks_current_default(monkeypatch) -> None:
    fake = FakeSoundDevice()
    monkeypatch.setattr(player_module, "sd", fake)
    instance = player_module.Player()

    assert (
        instance.output_device_identity()
        == "portaudio:0:output:7"
    )

    fake.default.device[1] = 99
    assert instance.output_device_identity() is None
