from __future__ import annotations

from types import SimpleNamespace

import numpy as np

from backend.audio import mic as mic_module


class FakeInputStream:
    def __init__(self, *, callback, **kwargs) -> None:
        self.callback = callback
        self.kwargs = kwargs

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def close(self) -> None:
        return None


class FakeSoundDevice:
    def __init__(self) -> None:
        self.stream: FakeInputStream | None = None

    def query_devices(self, kind=None):
        if kind == "input":
            return {"name": "test microphone"}
        return [{"name": "test microphone", "max_input_channels": 1}]

    def InputStream(self, **kwargs):
        self.stream = FakeInputStream(**kwargs)
        return self.stream


def _started_mic(monkeypatch):
    fake = FakeSoundDevice()
    monkeypatch.setattr(mic_module, "sd", fake)
    microphone = mic_module.Microphone(sample_rate=16000, channels=1)
    microphone.start()
    assert fake.stream is not None
    return microphone, fake.stream


def test_callback_preserves_existing_read_behavior_and_adds_timing(monkeypatch) -> None:
    microphone, stream = _started_mic(monkeypatch)
    source = np.array([[0.1], [-0.2], [0.3]], dtype=np.float32)

    stream.callback(
        source,
        len(source),
        {
            "inputBufferAdcTime": 10.25,
            "currentTime": 10.30,
        },
        SimpleNamespace(input_overflow=False, __bool__=lambda self: False),
    )

    assert np.allclose(microphone.read(), source[:, 0])
    chunks = microphone.timed_chunks()
    assert len(chunks) == 1
    assert chunks[0].sequence == 0
    assert chunks[0].sample_rate == 16000
    assert chunks[0].adc_time == 10.25
    assert chunks[0].current_time == 10.30
    assert not chunks[0].samples.flags.writeable

    source[:] = 0.9
    assert np.allclose(chunks[0].samples, [0.1, -0.2, 0.3])


def test_missing_timestamps_are_retained_as_unavailable(monkeypatch) -> None:
    microphone, stream = _started_mic(monkeypatch)

    stream.callback(
        np.zeros((4, 1), dtype=np.float32),
        4,
        object(),
        SimpleNamespace(input_overflow=False, __bool__=lambda self: False),
    )

    chunk = microphone.timed_chunks()[0]
    assert chunk.adc_time is None
    assert chunk.current_time is None


def test_overflow_marks_timing_discontinuous(monkeypatch) -> None:
    microphone, stream = _started_mic(monkeypatch)

    stream.callback(
        np.zeros((4, 1), dtype=np.float32),
        4,
        {
            "inputBufferAdcTime": 1.0,
            "currentTime": 1.1,
        },
        SimpleNamespace(input_overflow=True, __bool__=lambda self: True),
    )

    assert microphone.timing_status()["continuous"] is False
    assert microphone.timed_chunks()[0].overflowed is True


def test_clear_removes_pcm_and_timing_but_preserves_sequence(monkeypatch) -> None:
    microphone, stream = _started_mic(monkeypatch)

    stream.callback(
        np.ones((4, 1), dtype=np.float32),
        4,
        {
            "inputBufferAdcTime": 1.0,
            "currentTime": 1.1,
        },
        SimpleNamespace(input_overflow=False, __bool__=lambda self: False),
    )
    microphone.clear()

    assert microphone.read().size == 0
    assert microphone.timed_chunks() == ()
    assert microphone.timing_status() == {
        "chunks": 0,
        "continuous": True,
        "next_sequence": 1,
    }
