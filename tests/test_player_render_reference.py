from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest

from backend.audio import player as player_module
from backend.audio.render_reference import render_reference


class CallbackStop(Exception):
    pass


class CallbackAbort(Exception):
    pass


class FakeOutputStream:
    def __init__(
        self,
        *,
        samplerate,
        blocksize,
        channels,
        dtype,
        callback,
        finished_callback,
    ) -> None:
        self.samplerate = samplerate
        self.blocksize = blocksize
        self.channels = channels
        self.dtype = dtype
        self.callback = callback
        self.finished_callback = finished_callback
        self.closed = False

    def start(self) -> None:
        dac_time = 100.0
        while True:
            output = np.empty(
                (self.blocksize, self.channels),
                dtype=np.float32,
            )
            try:
                self.callback(
                    output,
                    self.blocksize,
                    {"outputBufferDacTime": dac_time},
                    None,
                )
            except CallbackStop:
                self.finished_callback()
                return
            except CallbackAbort:
                self.finished_callback()
                return
            dac_time += self.blocksize / self.samplerate

    def stop(self) -> None:
        return None

    def abort(self) -> None:
        self.finished_callback()

    def close(self) -> None:
        self.closed = True


class FakeSoundDevice:
    CallbackStop = CallbackStop
    CallbackAbort = CallbackAbort

    def __init__(self) -> None:
        self.stream: FakeOutputStream | None = None

    def query_devices(self, kind=None):
        return {"name": "test output"}

    def OutputStream(self, **kwargs):
        self.stream = FakeOutputStream(**kwargs)
        return self.stream


def _wav(path: Path, samples: np.ndarray, rate: int = 24000) -> None:
    pcm = (
        np.clip(samples, -1.0, 1.0) * 32767.0
    ).astype("<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(pcm.tobytes())


@pytest.mark.asyncio
async def test_portaudio_playback_publishes_exact_timestamped_blocks(
    monkeypatch,
    tmp_path,
) -> None:
    fake_sd = FakeSoundDevice()
    monkeypatch.setattr(player_module, "sd", fake_sd)

    path = tmp_path / "speech.wav"
    expected = np.linspace(-0.5, 0.5, 1000, dtype=np.float32)
    _wav(path, expected)

    instance = player_module.Player()
    duration = await instance.play(path)

    assert duration == pytest.approx(1000 / 24000)
    status = render_reference.status()
    assert status["continuous"] is True
    assert status["frames"] > 0

    frames = render_reference.snapshot()
    submitted = np.concatenate([frame.samples for frame in frames])
    decoded, _ = player_module.read_wav(path)

    assert np.allclose(
        submitted[: decoded.size],
        decoded,
    )
    assert np.allclose(submitted[decoded.size :], 0.0)
    assert frames[0].sample_rate == 24000
    assert frames[0].dac_time == 100.0
    assert fake_sd.stream is not None
    assert fake_sd.stream.closed is True


@pytest.mark.asyncio
async def test_missing_dac_timestamp_fails_closed_and_uses_fallback(
    monkeypatch,
    tmp_path,
) -> None:
    class MissingTimeStream(FakeOutputStream):
        def start(self) -> None:
            output = np.empty(
                (self.blocksize, self.channels),
                dtype=np.float32,
            )
            try:
                self.callback(
                    output,
                    self.blocksize,
                    object(),
                    None,
                )
            except CallbackAbort:
                self.finished_callback()

    fake_sd = FakeSoundDevice()
    fake_sd.OutputStream = lambda **kwargs: MissingTimeStream(**kwargs)
    monkeypatch.setattr(player_module, "sd", fake_sd)

    instance = player_module.Player()

    async def fake_fallback(path, duration, on_level):
        instance._playing = False
        return duration

    monkeypatch.setattr(instance, "_play_subprocess", fake_fallback)

    path = tmp_path / "speech.wav"
    _wav(path, np.ones(100, dtype=np.float32))

    await instance.play(path)

    assert render_reference.continuous is False
    assert render_reference.snapshot() == ()


@pytest.mark.asyncio
async def test_subprocess_only_path_has_no_valid_render_reference(
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.setattr(player_module, "sd", None)
    instance = player_module.Player()

    async def fake_fallback(path, duration, on_level):
        instance._playing = False
        return duration

    monkeypatch.setattr(instance, "_play_subprocess", fake_fallback)

    path = tmp_path / "speech.wav"
    _wav(path, np.ones(100, dtype=np.float32))

    await instance.play(path)

    assert render_reference.continuous is False
    assert render_reference.snapshot() == ()
