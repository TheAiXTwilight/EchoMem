from __future__ import annotations

import asyncio

import pytest

from backend.audio.barge_in import ResidualSpeechEvaluation
from backend.audio.barge_in_observer import BargeInObserver


def _evaluation(candidate: bool) -> ResidualSpeechEvaluation:
    return ResidualSpeechEvaluation(
        candidate=candidate,
        reason=(
            "residual_speech"
            if candidate
            else "insufficient_residual_speech"
        ),
        voiced_frames=6 if candidate else 0,
        total_frames=10,
        voiced_ratio=0.6 if candidate else 0.0,
        cancellation_reason="prevalidated_path",
    )


@pytest.mark.asyncio
async def test_observer_reports_candidate_without_stopping_playback() -> None:
    playing = [True]
    calls = [False, True, False]

    async def evaluate():
        candidate = calls.pop(0)
        if not calls:
            playing[0] = False
        return _evaluation(candidate)

    observer = BargeInObserver(interval_s=0.001)
    summary = await observer.observe(
        is_playing=lambda: playing[0],
        evaluate=evaluate,
    )

    assert summary.evaluations == 3
    assert summary.candidates == 1
    assert summary.candidate_seen is True
    assert summary.stopped_reason == "playback_completed"


@pytest.mark.asyncio
async def test_observer_handles_playback_that_never_started() -> None:
    observer = BargeInObserver(interval_s=0.001)
    called = False

    def evaluate():
        nonlocal called
        called = True
        return _evaluation(True)

    summary = await observer.observe(
        is_playing=lambda: False,
        evaluate=evaluate,
    )

    assert called is False
    assert summary.evaluations == 0
    assert summary.candidate_seen is False
    assert summary.stopped_reason == "playback_completed"


@pytest.mark.asyncio
async def test_observer_is_bounded_when_playback_state_is_stuck() -> None:
    observer = BargeInObserver(
        interval_s=0.001,
        maximum_evaluations=3,
    )

    summary = await observer.observe(
        is_playing=lambda: True,
        evaluate=lambda: _evaluation(False),
    )

    assert summary.evaluations == 3
    assert summary.candidates == 0
    assert summary.candidate_seen is False
    assert summary.stopped_reason == "evaluation_limit"


@pytest.mark.asyncio
async def test_observer_aggregates_content_free_metric_ranges() -> None:
    playing = [True]
    results = [
        ResidualSpeechEvaluation(
            candidate=False,
            reason="render_correlated_leakage",
            voiced_frames=8,
            total_frames=10,
            voiced_ratio=0.8,
            cancellation_reason="prevalidated_path",
            render_correlation=0.7,
            residual_to_microphone_ratio=0.08,
        ),
        ResidualSpeechEvaluation(
            candidate=True,
            reason="residual_speech",
            voiced_frames=9,
            total_frames=10,
            voiced_ratio=0.9,
            cancellation_reason="prevalidated_path",
            render_correlation=0.1,
            residual_to_microphone_ratio=0.6,
        ),
    ]

    def evaluate():
        result = results.pop(0)
        if not results:
            playing[0] = False
        return result

    summary = await BargeInObserver(
        interval_s=0.001
    ).observe(
        is_playing=lambda: playing[0],
        evaluate=evaluate,
    )

    assert summary.reason_counts == {
        "render_correlated_leakage": 1,
        "residual_speech": 1,
    }
    assert summary.minimum_render_correlation == 0.1
    assert summary.maximum_render_correlation == 0.7
    assert summary.minimum_residual_ratio == 0.08
    assert summary.maximum_residual_ratio == 0.6
    assert summary.candidate_minimum_render_correlation == 0.1
    assert summary.candidate_maximum_residual_ratio == 0.6


@pytest.mark.asyncio
async def test_observer_aggregates_content_free_metric_ranges() -> None:
    playing = [True]
    results = [
        ResidualSpeechEvaluation(
            candidate=False,
            reason="render_correlated_leakage",
            voiced_frames=8,
            total_frames=10,
            voiced_ratio=0.8,
            cancellation_reason="prevalidated_path",
            render_correlation=0.7,
            residual_to_microphone_ratio=0.08,
        ),
        ResidualSpeechEvaluation(
            candidate=True,
            reason="residual_speech",
            voiced_frames=9,
            total_frames=10,
            voiced_ratio=0.9,
            cancellation_reason="prevalidated_path",
            render_correlation=0.1,
            residual_to_microphone_ratio=0.6,
        ),
    ]

    def evaluate():
        result = results.pop(0)
        if not results:
            playing[0] = False
        return result

    summary = await BargeInObserver(
        interval_s=0.001
    ).observe(
        is_playing=lambda: playing[0],
        evaluate=evaluate,
    )

    assert summary.reason_counts == {
        "render_correlated_leakage": 1,
        "residual_speech": 1,
    }
    assert summary.minimum_render_correlation == 0.1
    assert summary.maximum_render_correlation == 0.7
    assert summary.minimum_residual_ratio == 0.08
    assert summary.maximum_residual_ratio == 0.6
    assert summary.candidate_minimum_render_correlation == 0.1
    assert summary.candidate_maximum_residual_ratio == 0.6
