"""Observation-only residual-speech polling during audio playback."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from .barge_in import ResidualSpeechEvaluation


@dataclass(frozen=True, slots=True)
class ObservationSummary:
    evaluations: int
    candidates: int
    candidate_seen: bool
    stopped_reason: str
    reason_counts: dict[str, int] = field(default_factory=dict)
    minimum_render_correlation: float | None = None
    maximum_render_correlation: float | None = None
    minimum_residual_ratio: float | None = None
    maximum_residual_ratio: float | None = None
    minimum_voiced_ratio: float | None = None
    maximum_voiced_ratio: float | None = None
    candidate_minimum_render_correlation: float | None = None
    candidate_maximum_render_correlation: float | None = None
    candidate_minimum_residual_ratio: float | None = None
    candidate_maximum_residual_ratio: float | None = None
    candidate_minimum_voiced_ratio: float | None = None
    candidate_maximum_voiced_ratio: float | None = None


class BargeInObserver:
    """Poll residual evaluation without controlling playback."""

    def __init__(
        self,
        *,
        interval_s: float = 0.15,
        maximum_evaluations: int = 100,
    ) -> None:
        if interval_s <= 0.0:
            raise ValueError("interval_s must be positive")
        if maximum_evaluations < 1:
            raise ValueError(
                "maximum_evaluations must be positive"
            )
        self.interval_s = float(interval_s)
        self.maximum_evaluations = int(maximum_evaluations)

    async def observe(
        self,
        *,
        is_playing: Callable[[], bool],
        evaluate: Callable[
            [],
            ResidualSpeechEvaluation
            | Awaitable[ResidualSpeechEvaluation],
        ],
    ) -> ObservationSummary:
        """Evaluate while playback remains active without stopping it."""
        evaluations = 0
        candidates = 0
        reason_counts: dict[str, int] = {}

        correlations: list[float] = []
        residual_ratios: list[float] = []
        voiced_ratios: list[float] = []

        candidate_correlations: list[float] = []
        candidate_residual_ratios: list[float] = []
        candidate_voiced_ratios: list[float] = []

        await asyncio.sleep(0)

        while is_playing():
            if evaluations >= self.maximum_evaluations:
                return _summary(
                    evaluations=evaluations,
                    candidates=candidates,
                    stopped_reason="evaluation_limit",
                    reason_counts=reason_counts,
                    correlations=correlations,
                    residual_ratios=residual_ratios,
                    voiced_ratios=voiced_ratios,
                    candidate_correlations=candidate_correlations,
                    candidate_residual_ratios=candidate_residual_ratios,
                    candidate_voiced_ratios=candidate_voiced_ratios,
                )

            value = evaluate()
            if isinstance(value, Awaitable):
                result = await value
            else:
                result = value

            evaluations += 1
            reason_counts[result.reason] = (
                reason_counts.get(result.reason, 0) + 1
            )

            correlations.append(float(result.render_correlation))
            residual_ratios.append(
                float(result.residual_to_microphone_ratio)
            )
            voiced_ratios.append(float(result.voiced_ratio))

            if result.candidate:
                candidates += 1
                candidate_correlations.append(
                    float(result.render_correlation)
                )
                candidate_residual_ratios.append(
                    float(result.residual_to_microphone_ratio)
                )
                candidate_voiced_ratios.append(
                    float(result.voiced_ratio)
                )

            await asyncio.sleep(self.interval_s)

        return _summary(
            evaluations=evaluations,
            candidates=candidates,
            stopped_reason="playback_completed",
            reason_counts=reason_counts,
            correlations=correlations,
            residual_ratios=residual_ratios,
            voiced_ratios=voiced_ratios,
            candidate_correlations=candidate_correlations,
            candidate_residual_ratios=candidate_residual_ratios,
            candidate_voiced_ratios=candidate_voiced_ratios,
        )


def _bounds(
    values: list[float],
) -> tuple[float | None, float | None]:
    if not values:
        return None, None
    return min(values), max(values)


def _summary(
    *,
    evaluations: int,
    candidates: int,
    stopped_reason: str,
    reason_counts: dict[str, int],
    correlations: list[float],
    residual_ratios: list[float],
    voiced_ratios: list[float],
    candidate_correlations: list[float],
    candidate_residual_ratios: list[float],
    candidate_voiced_ratios: list[float],
) -> ObservationSummary:
    minimum_correlation, maximum_correlation = _bounds(
        correlations
    )
    minimum_residual, maximum_residual = _bounds(
        residual_ratios
    )
    minimum_voiced, maximum_voiced = _bounds(
        voiced_ratios
    )
    candidate_minimum_correlation, candidate_maximum_correlation = (
        _bounds(candidate_correlations)
    )
    candidate_minimum_residual, candidate_maximum_residual = _bounds(
        candidate_residual_ratios
    )
    candidate_minimum_voiced, candidate_maximum_voiced = _bounds(
        candidate_voiced_ratios
    )

    return ObservationSummary(
        evaluations=evaluations,
        candidates=candidates,
        candidate_seen=candidates > 0,
        stopped_reason=stopped_reason,
        reason_counts=dict(reason_counts),
        minimum_render_correlation=minimum_correlation,
        maximum_render_correlation=maximum_correlation,
        minimum_residual_ratio=minimum_residual,
        maximum_residual_ratio=maximum_residual,
        minimum_voiced_ratio=minimum_voiced,
        maximum_voiced_ratio=maximum_voiced,
        candidate_minimum_render_correlation=(
            candidate_minimum_correlation
        ),
        candidate_maximum_render_correlation=(
            candidate_maximum_correlation
        ),
        candidate_minimum_residual_ratio=(
            candidate_minimum_residual
        ),
        candidate_maximum_residual_ratio=(
            candidate_maximum_residual
        ),
        candidate_minimum_voiced_ratio=(
            candidate_minimum_voiced
        ),
        candidate_maximum_voiced_ratio=(
            candidate_maximum_voiced
        ),
    )
