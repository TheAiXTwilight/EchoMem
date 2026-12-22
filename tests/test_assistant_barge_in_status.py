from __future__ import annotations

from backend.services.assistant import AssistantService


def test_barge_in_status_starts_content_free() -> None:
    service = AssistantService()
    observation = service.status()["barge_in"]["last_observation"]

    assert observation["evaluations"] == 0
    assert observation["candidates"] == 0
    assert observation["candidate_seen"] is False
    assert observation["stopped_reason"] == "not_run"
    assert observation["reason_counts"] == {}

    serialized = repr(observation).casefold()
    assert "transcript" not in serialized
    assert "samples" not in serialized
    assert "device" not in serialized
    assert "weights" not in serialized


def test_observation_status_is_returned_as_copy() -> None:
    service = AssistantService()
    first = service.status()["barge_in"]["last_observation"]
    first["candidate_seen"] = True

    second = service.status()["barge_in"]["last_observation"]
    assert second["candidate_seen"] is False
