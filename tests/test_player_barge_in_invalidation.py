from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest

from backend.audio import player as player_module


class InvalidationRecorder:
    def __init__(self) -> None:
        self.reasons: list[str] = []

    def invalidate(self, reason: str) -> None:
        self.reasons.append(reason)


def _wav(path: Path) -> None:
    samples = (
        np.zeros(240, dtype=np.float32) * 32767.0
    ).astype("<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(24000)
        handle.writeframes(samples.tobytes())


def test_manual_stop_invalidates_only_active_playback(
    monkeypatch,
) -> None:
    recorder = InvalidationRecorder()
    monkeypatch.setattr(
        player_module,
        "barge_in",
        recorder,
    )
    instance = player_module.Player()

    instance.stop()
    assert recorder.reasons == []

    instance._playing = True
    instance.stop()
    assert recorder.reasons == ["playback_stopped"]


@pytest.mark.asyncio
async def test_subprocess_path_invalidates_render_eligibility(
    monkeypatch,
    tmp_path,
) -> None:
    recorder = InvalidationRecorder()
    monkeypatch.setattr(
        player_module,
        "barge_in",
        recorder,
    )
    monkeypatch.setattr(player_module, "sd", None)

    instance = player_module.Player()

    async def fake_subprocess(path, duration, on_level):
        instance._playing = False
        return duration

    monkeypatch.setattr(
        instance,
        "_play_subprocess",
        fake_subprocess,
    )

    path = tmp_path / "probe.wav"
    _wav(path)
    await instance.play(path)

    assert recorder.reasons == [
        "render_reference_unavailable"
    ]


@pytest.mark.asyncio
async def test_portaudio_failure_invalidates_before_fallback(
    monkeypatch,
    tmp_path,
) -> None:
    recorder = InvalidationRecorder()
    monkeypatch.setattr(
        player_module,
        "barge_in",
        recorder,
    )

    class FakeSoundDevice:
        pass

    monkeypatch.setattr(
        player_module,
        "sd",
        FakeSoundDevice(),
    )

    instance = player_module.Player()

    async def fail_portaudio(*args, **kwargs):
        raise RuntimeError("test failure")

    async def fake_subprocess(path, duration, on_level):
        instance._playing = False
        return duration

    monkeypatch.setattr(
        instance,
        "_play_portaudio",
        fail_portaudio,
    )
    monkeypatch.setattr(
        instance,
        "_play_subprocess",
        fake_subprocess,
    )

    path = tmp_path / "probe.wav"
    _wav(path)
    await instance.play(path)

    assert recorder.reasons == [
        "portaudio_playback_failed",
        "render_reference_unavailable",
    ]
