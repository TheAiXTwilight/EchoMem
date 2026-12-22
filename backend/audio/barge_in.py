"""Fail-closed coordinator for future AEC-based barge-in.

This module owns only bounded process-local calibration state. It does not
open audio devices, monitor speech, stop playback, or persist audio.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, Callable

import numpy as np

from ..core.config import settings
from .echo_alignment import AlignmentError, align_audio_timelines
from .echo_cancel import CancellationResult, cancel_echo_nlms
from .echo_delay import DelayEstimate, estimate_echo_delay
from .echo_path_state import EchoPathSnapshot, EchoPathState


@dataclass(frozen=True, slots=True)
class ResidualSpeechEvaluation:
    candidate: bool
    reason: str
    voiced_frames: int
    total_frames: int
    voiced_ratio: float
    cancellation_reason: str | None
    render_correlation: float = 0.0
    residual_to_microphone_ratio: float = 0.0


class BargeInCoordinator:
    """Own validated echo-path state while barge-in remains feature-gated."""

    def __init__(
        self,
        *,
        vad_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._path = EchoPathState(maximum_age_s=300.0)
        self._armed = False
        self._reason = "disabled"
        self._vad_factory = vad_factory

    @property
    def enabled(self) -> bool:
        return bool(settings.barge_in_enabled)

    def calibrate(
        self,
        *,
        delay: DelayEstimate,
        cancellation: CancellationResult,
        sample_rate: int,
        input_device: str,
        output_device: str,
    ) -> bool:
        """Accept state only when the feature and both quality gates pass."""
        with self._lock:
            if not self.enabled:
                self._path.invalidate("disabled")
                self._armed = False
                self._reason = "disabled"
                return False

            accepted = self._path.calibrate(
                delay=delay,
                cancellation=cancellation,
                sample_rate=sample_rate,
                input_device=input_device,
                output_device=output_device,
            )
            self._armed = accepted
            self._reason = (
                "calibrated"
                if accepted
                else self._path.invalid_reason or "calibration_failed"
            )
            return accepted

    def observe_completed_playback(
        self,
        *,
        render_frames: Any,
        microphone_chunks: Any,
        input_device: str | None,
        output_device: str | None,
        sample_rate: int,
        filter_length: int,
    ) -> bool:
        """Calibrate from one completed playback without enabling interruption."""
        if not self.enabled:
            self.invalidate("disabled")
            return False
        if not input_device or not output_device:
            self.invalidate("device_identity_unavailable")
            return False

        try:
            aligned = align_audio_timelines(
                render_frames,
                microphone_chunks,
                max_seconds=4.0,
            )
            if aligned.sample_rate != int(sample_rate):
                self.invalidate("sample_rate_mismatch")
                return False

            delay = estimate_echo_delay(
                aligned.reference,
                aligned.microphone,
                sample_rate=aligned.sample_rate,
                min_delay_ms=1.0,
                max_delay_ms=300.0,
                min_correlation=0.20,
                min_peak_margin=0.025,
            )
            if not delay.reliable:
                self.invalidate(f"delay_{delay.reason}")
                return False

            cancellation = cancel_echo_nlms(
                aligned.reference,
                aligned.microphone,
                delay_samples=delay.delay_samples,
                filter_length=int(filter_length),
                step_size=0.15,
                minimum_reduction_db=3.0,
            )
            if not cancellation.reliable:
                self.invalidate(
                    f"cancellation_{cancellation.reason}"
                )
                return False

            return self.calibrate(
                delay=delay,
                cancellation=cancellation,
                sample_rate=aligned.sample_rate,
                input_device=input_device,
                output_device=output_device,
            )
        except AlignmentError as exc:
            self.invalidate(f"alignment_{exc}")
            return False
        except (TypeError, ValueError, RuntimeError):
            self.invalidate("calibration_failed")
            return False

    def evaluate_residual_speech(
        self,
        *,
        render_frames: Any,
        microphone_chunks: Any,
        input_device: str | None,
        output_device: str | None,
        sample_rate: int,
        filter_length: int,
        minimum_voiced_frames: int = 5,
        minimum_voiced_ratio: float = 0.10,
        maximum_render_correlation: float = 0.25,
        minimum_residual_ratio: float = 0.10,
    ) -> ResidualSpeechEvaluation:
        """Evaluate an AEC residual without stopping playback."""
        if not self.enabled:
            return ResidualSpeechEvaluation(
                False, "disabled", 0, 0, 0.0, None
            )
        if not input_device or not output_device:
            self.invalidate("device_identity_unavailable")
            return ResidualSpeechEvaluation(
                False,
                "device_identity_unavailable",
                0,
                0,
                0.0,
                None,
            )
        if minimum_voiced_frames < 1:
            raise ValueError("minimum_voiced_frames must be positive")
        if not 0.0 < minimum_voiced_ratio <= 1.0:
            raise ValueError(
                "minimum_voiced_ratio must be in (0, 1]"
            )
        if not 0.0 <= maximum_render_correlation <= 1.0:
            raise ValueError(
                "maximum_render_correlation must be between zero and one"
            )
        if not 0.0 <= minimum_residual_ratio <= 1.0:
            raise ValueError(
                "minimum_residual_ratio must be between zero and one"
            )

        snapshot = self.current(
            sample_rate=sample_rate,
            filter_length=filter_length,
            input_device=input_device,
            output_device=output_device,
        )
        if snapshot is None:
            return ResidualSpeechEvaluation(
                False,
                "echo_path_unavailable",
                0,
                0,
                0.0,
                None,
            )

        try:
            aligned = align_audio_timelines(
                render_frames,
                microphone_chunks,
                max_seconds=1.5,
            )
            if aligned.sample_rate != int(sample_rate):
                self.invalidate("sample_rate_mismatch")
                return ResidualSpeechEvaluation(
                    False,
                    "sample_rate_mismatch",
                    0,
                    0,
                    0.0,
                    None,
                )

            cancellation = cancel_echo_nlms(
                aligned.reference,
                aligned.microphone,
                delay_samples=snapshot.delay_samples,
                filter_length=snapshot.filter_length,
                step_size=0.15,
                minimum_reduction_db=None,
                initial_weights=snapshot.weights,
                adaptation_enabled=False,
            )
            if (
                not cancellation.reliable
                or cancellation.reason != "prevalidated_path"
            ):
                self.invalidate("residual_cancellation_failed")
                return ResidualSpeechEvaluation(
                    False,
                    "residual_cancellation_failed",
                    0,
                    0,
                    0.0,
                    cancellation.reason,
                )

            vad = self._make_vad()
            voiced, total = _count_voiced_frames(
                cancellation.residual,
                aligned.sample_rate,
                vad,
            )
            ratio = voiced / total if total else 0.0
            render_correlation = _delayed_render_correlation(
                aligned.reference,
                cancellation.residual,
                snapshot.delay_samples,
            )
            microphone_power = float(np.mean(
                aligned.microphone.astype(np.float64) ** 2
            ))
            residual_power = float(np.mean(
                cancellation.residual.astype(np.float64) ** 2
            ))
            residual_ratio = (
                residual_power / microphone_power
                if microphone_power > 1e-12
                else 0.0
            )

            vad_passed = (
                voiced >= minimum_voiced_frames
                and ratio >= minimum_voiced_ratio
            )
            leakage_rejected = (
                render_correlation
                > maximum_render_correlation
            )
            residual_too_weak = (
                residual_ratio < minimum_residual_ratio
            )
            candidate = (
                vad_passed
                and not leakage_rejected
                and not residual_too_weak
            )

            if candidate:
                reason = "residual_speech"
            elif leakage_rejected:
                reason = "render_correlated_leakage"
            elif residual_too_weak:
                reason = "residual_too_weak"
            else:
                reason = "insufficient_residual_speech"

            return ResidualSpeechEvaluation(
                candidate=candidate,
                reason=reason,
                voiced_frames=voiced,
                total_frames=total,
                voiced_ratio=ratio,
                cancellation_reason=cancellation.reason,
                render_correlation=render_correlation,
                residual_to_microphone_ratio=residual_ratio,
            )
        except AlignmentError as exc:
            reason = f"alignment_{exc}"
            self.invalidate(reason)
            return ResidualSpeechEvaluation(
                False, reason, 0, 0, 0.0, None
            )
        except (TypeError, ValueError, RuntimeError):
            self.invalidate("residual_evaluation_failed")
            return ResidualSpeechEvaluation(
                False,
                "residual_evaluation_failed",
                0,
                0,
                0.0,
                None,
            )

    def _make_vad(self) -> Any:
        if self._vad_factory is not None:
            return self._vad_factory()
        try:
            import webrtcvad
        except Exception as exc:
            raise RuntimeError("residual VAD unavailable") from exc
        return webrtcvad.Vad(2)

    def current(
        self,
        *,
        sample_rate: int,
        filter_length: int,
        input_device: str,
        output_device: str,
    ) -> EchoPathSnapshot | None:
        """Return state only while enabled, armed, current, and matching."""
        with self._lock:
            if not self.enabled:
                self._path.invalidate("disabled")
                self._armed = False
                self._reason = "disabled"
                return None
            if not self._armed:
                return None

            snapshot = self._path.current(
                sample_rate=sample_rate,
                filter_length=filter_length,
                input_device=input_device,
                output_device=output_device,
            )
            if snapshot is None:
                self._armed = False
                self._reason = (
                    self._path.invalid_reason or "state_unavailable"
                )
            return snapshot

    def invalidate(self, reason: str) -> None:
        with self._lock:
            self._path.invalidate(reason)
            self._armed = False
            self._reason = str(reason or "unspecified")

    def status(self) -> dict[str, Any]:
        """Return content-free state; never expose devices or coefficients."""
        with self._lock:
            enabled = self.enabled
            return {
                "enabled": enabled,
                "armed": bool(enabled and self._armed),
                "reason": self._reason if enabled else "disabled",
                "interrupt_capable": False,
            }


def _delayed_render_correlation(
    reference: np.ndarray,
    residual: np.ndarray,
    delay_samples: int,
) -> float:
    """Return absolute normalized correlation at the validated echo delay."""
    delay = max(0, int(delay_samples))
    overlap = min(
        reference.size,
        residual.size - delay,
    )
    if overlap < 32:
        return 1.0

    render = reference[:overlap].astype(
        np.float64,
        copy=False,
    )
    remaining = residual[
        delay : delay + overlap
    ].astype(np.float64, copy=False)

    render = render - float(np.mean(render))
    remaining = remaining - float(np.mean(remaining))

    denominator = float(np.sqrt(
        np.dot(render, render)
        * np.dot(remaining, remaining)
    ))
    if denominator <= 1e-12:
        return 0.0

    return float(min(
        1.0,
        abs(float(np.dot(render, remaining)) / denominator),
    ))


def _count_voiced_frames(
    signal: np.ndarray,
    sample_rate: int,
    vad: Any,
) -> tuple[int, int]:
    if int(sample_rate) not in (8000, 16000, 32000, 48000):
        raise ValueError("unsupported VAD sample rate")

    frame_samples = int(sample_rate * 0.03)
    pcm = (
        np.clip(signal, -1.0, 1.0) * 32767.0
    ).astype("<i2")

    voiced = 0
    total = 0
    for start in range(
        0,
        pcm.size - frame_samples + 1,
        frame_samples,
    ):
        frame = pcm[start : start + frame_samples]
        total += 1
        if vad.is_speech(frame.tobytes(), sample_rate):
            voiced += 1
    return voiced, total


barge_in = BargeInCoordinator()


__all__ = [
    "BargeInCoordinator",
    "ResidualSpeechEvaluation",
    "barge_in",
]
