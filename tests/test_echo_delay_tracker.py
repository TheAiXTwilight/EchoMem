from __future__ import annotations

from backend.audio.echo_delay import DelayEstimate
from backend.audio.echo_delay_tracker import EchoDelayTracker


def _estimate(
    samples: int,
    *,
    reliable: bool = True,
    reason: str = "ok",
) -> DelayEstimate:
    return DelayEstimate(
        delay_samples=samples,
        delay_ms=samples * 1000.0 / 16000,
        correlation=0.6 if reliable else 0.1,
        peak_margin=0.2 if reliable else 0.0,
        reliable=reliable,
        reason=reason,
    )


def test_tracker_uses_median_of_reliable_observations() -> None:
    now = [100.0]
    tracker = EchoDelayTracker(
        sample_rate=16000,
        clock=lambda: now[0],
    )

    assert tracker.observe(_estimate(896))
    assert tracker.observe(_estimate(928))
    assert tracker.observe(_estimate(912))

    current = tracker.current()
    assert current is not None
    assert current.delay_samples == 912
    assert current.delay_ms == 57.0
    assert current.observations == 3
    assert current.age_s == 0.0


def test_tracker_rejects_unreliable_estimate() -> None:
    tracker = EchoDelayTracker(sample_rate=16000)

    assert not tracker.observe(
        _estimate(
            912,
            reliable=False,
            reason="weak_correlation",
        )
    )
    assert tracker.current() is None


def test_tracker_rejects_sudden_delay_jump() -> None:
    tracker = EchoDelayTracker(
        sample_rate=16000,
        maximum_jump_ms=20.0,
    )

    assert tracker.observe(_estimate(912))
    assert not tracker.observe(_estimate(1600))

    current = tracker.current()
    assert current is not None
    assert current.delay_samples == 912
    assert current.observations == 1


def test_tracker_expires_stale_calibration() -> None:
    now = [10.0]
    tracker = EchoDelayTracker(
        sample_rate=16000,
        maximum_age_s=5.0,
        clock=lambda: now[0],
    )

    assert tracker.observe(_estimate(912))
    assert tracker.current() is not None

    now[0] = 16.0
    assert tracker.current() is None
