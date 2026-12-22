"""Audio playback for spoken responses.

Prefers PortAudio (``sounddevice``) and falls back to a blocking
``ffplay``/``aplay``/``afplay`` subprocess. Both paths return control to the
caller so the assistant loop can stream ``audio_level`` events *while* the
audio is playing, which is what drives the orb during the ``speaking`` phase.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import subprocess
import wave
from pathlib import Path
from typing import Any

import numpy as np

from .barge_in import barge_in
from .base_shim import sd
from .output_renderer import OutputBlockRenderer
from .render_reference import render_reference

logger = logging.getLogger("echomem.player")


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as handle:
        rate = handle.getframerate()
        raw = handle.readframes(handle.getnframes())
    return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0, rate


class Player:
    """Non-blocking, cancellable audio playback."""

    name = "audio-player"

    def __init__(self) -> None:
        self._stop_event = asyncio.Event()
        self._process: asyncio.subprocess.Process | None = None
        self._stream: Any = None
        self._playing = False

    @property
    def playing(self) -> bool:
        return self._playing

    def stop(self) -> None:
        """Stop current playback as soon as possible."""
        if self._playing:
            barge_in.invalidate("playback_stopped")
        self._stop_event.set()
        stream = self._stream
        if stream is not None:
            try:
                stream.abort()
            except Exception:
                try:
                    stream.stop()
                except Exception:
                    pass
        process = self._process
        if process is not None and process.returncode is None:
            try:
                process.terminate()
            except ProcessLookupError:
                pass

    def available(self) -> tuple[bool, str]:
        if sd is not None:
            try:
                sd.query_devices(kind="output")
                return True, "portaudio output device available"
            except Exception as exc:
                return False, f"no output device: {exc}"
        for binary in ("ffplay", "aplay", "afplay", "paplay"):
            if shutil.which(binary):
                return True, f"fallback binary {binary!r} available"
        return False, "no audio output path (no portaudio, no ffplay/aplay/afplay)"

    def describe(self) -> dict[str, Any]:
        ok, detail = self.available()
        return {"engine": self.name, "available": ok, "detail": detail}

    def output_device_identity(self) -> str | None:
        """Return a content-free identity for the current output device."""
        if sd is None:
            return None
        try:
            device = int(sd.default.device[1])
            info = sd.query_devices(device)
            hostapi = int(info.get("hostapi", -1))
            channels = int(info.get("max_output_channels", 0))
        except Exception:
            return None
        if channels < 1:
            return None
        return f"portaudio:{hostapi}:output:{device}"

    async def play(self, path: Path, on_level: Any = None) -> float:
        """Play a WAV file; invoke ``on_level`` with the envelope while playing."""
        self._stop_event.clear()
        self._playing = True
        wav_path = Path(path)
        if not wav_path.exists():
            self._playing = False
            raise FileNotFoundError(f"audio file missing: {wav_path}")

        samples, rate = await asyncio.get_running_loop().run_in_executor(
            None,
            read_wav,
            wav_path,
        )
        duration = len(samples) / float(rate) if rate else 0.0

        if sd is not None:
            try:
                return await self._play_portaudio(
                    samples,
                    rate,
                    duration,
                    on_level,
                )
            except Exception as exc:
                render_reference.invalidate()
                barge_in.invalidate("portaudio_playback_failed")
                logger.warning(
                    "portaudio playback failed (%s), trying subprocess",
                    exc,
                )

        # External players provide no callback timing or exact render feed.
        render_reference.invalidate()
        barge_in.invalidate("render_reference_unavailable")
        return await self._play_subprocess(wav_path, duration, on_level)

    async def _play_portaudio(
        self,
        samples: np.ndarray,
        rate: int,
        duration: float,
        on_level: Any,
    ) -> float:
        """Play through an explicit callback stream with an exact render feed."""
        if sd is None:
            raise RuntimeError("PortAudio unavailable")

        loop = asyncio.get_running_loop()
        finished = asyncio.Event()
        callback_errors: list[BaseException] = []
        renderer = OutputBlockRenderer(
            samples,
            rate,
            render_reference,
        )

        def _finished_callback() -> None:
            loop.call_soon_threadsafe(finished.set)

        def _callback(
            outdata: np.ndarray,
            frames: int,
            time_info: Any,
            status: Any,
        ) -> None:
            del frames
            try:
                if status:
                    renderer.invalidate()
                    barge_in.invalidate("portaudio_output_status")
                    logger.debug("playback status %s", status)

                if self._stop_event.is_set():
                    outdata.fill(0.0)
                    renderer.invalidate()
                    raise sd.CallbackStop

                dac_time = _time_value(
                    time_info,
                    "outputBufferDacTime",
                )
                if dac_time is None:
                    raise RuntimeError(
                        "PortAudio output DAC timestamp unavailable"
                    )

                result = renderer.render(
                    outdata,
                    dac_time=dac_time,
                )
                if result.complete:
                    raise sd.CallbackStop
            except sd.CallbackStop:
                raise
            except BaseException as exc:
                callback_errors.append(exc)
                renderer.invalidate()
                barge_in.invalidate("portaudio_callback_failed")
                outdata.fill(0.0)
                raise sd.CallbackAbort

        blocksize = max(1, int(rate * 0.02))
        stream = sd.OutputStream(
            samplerate=rate,
            blocksize=blocksize,
            channels=1,
            dtype="float32",
            callback=_callback,
            finished_callback=_finished_callback,
        )
        self._stream = stream

        envelope_task: asyncio.Task | None = None
        try:
            stream.start()
            if on_level is not None:
                envelope_task = asyncio.create_task(
                    _stream_envelope(
                        samples,
                        rate,
                        duration,
                        on_level,
                        stop_event=self._stop_event,
                    )
                )

            await asyncio.wait_for(
                finished.wait(),
                timeout=max(2.0, duration + 2.0),
            )

            if callback_errors:
                raise RuntimeError(
                    f"PortAudio callback failed: {callback_errors[0]}"
                )

            if envelope_task is not None:
                await envelope_task

            self._playing = False
            return duration
        except asyncio.TimeoutError as exc:
            renderer.invalidate()
            barge_in.invalidate("playback_timeout")
            raise RuntimeError(
                "PortAudio playback completion timed out"
            ) from exc
        finally:
            if envelope_task is not None and not envelope_task.done():
                envelope_task.cancel()
                try:
                    await envelope_task
                except asyncio.CancelledError:
                    pass

            try:
                stream.stop()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass
            self._stream = None

    async def _play_subprocess(self, path: Path, duration: float, on_level: Any) -> float:
        for binary, args in (
            ("ffplay", ["-nodisp", "-autoexit", "-loglevel", "quiet", str(path)]),
            ("aplay", ["-q", str(path)]),
            ("afplay", [str(path)]),
            ("paplay", [str(path)]),
        ):
            executable = shutil.which(binary)
            if not executable:
                continue
            process = await asyncio.create_subprocess_exec(
                executable,
                *args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self._process = process
            if on_level is not None:
                await _stream_envelope(
                    None,
                    0,
                    duration,
                    on_level,
                    stop_event=self._stop_event,
                )
            if self._stop_event.is_set() and process.returncode is None:
                process.terminate()
            await process.wait()
            self._process = None
            self._playing = False
            return duration
        logger.warning("no audio output available; response was synthesised but not played")
        if on_level is not None:
            await _stream_envelope(None, 0, duration, on_level)
        return duration


def _time_value(time_info: Any, name: str) -> float | None:
    """Read one finite PortAudio timestamp from object or mapping forms."""
    try:
        value = (
            time_info.get(name)
            if hasattr(time_info, "get")
            else getattr(time_info, name)
        )
        parsed = float(value)
    except (AttributeError, TypeError, ValueError):
        return None
    return parsed if np.isfinite(parsed) else None


async def _stream_envelope(
    samples: np.ndarray | None,
    rate: int,
    duration: float,
    on_level: Any,
    window_ms: int = 60,
    stop_event: asyncio.Event | None = None,
) -> None:
    """Walk an RMS envelope and emit levels in real time during playback."""
    envelope: list[float]
    if samples is not None and rate:
        from ..models.tts import rms_envelope

        envelope = rms_envelope(samples, rate, window_ms)
    else:
        import math

        frames = max(1, int(duration / (window_ms / 1000.0)))
        envelope = [round(0.45 + 0.45 * abs(math.sin(index / max(1.0, frames / 6.0))), 4) for index in range(frames)]

    step = window_ms / 1000.0
    for level in envelope:
        if stop_event is not None and stop_event.is_set():
            break
        if on_level is not None:
            await on_level(level)
        await asyncio.sleep(step)


player = Player()


