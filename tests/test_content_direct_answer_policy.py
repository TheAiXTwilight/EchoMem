"""Content questions receive direct, sufficiently complete answers."""

from __future__ import annotations

from backend.models.vlm import SYSTEM_QA
from backend.retrieval.retriever import (
    _rerank_content_title_hits,
    _title_match_strength,
)
from backend.services.assistant import (
    _spoken_answer,
)


def _hit(
    title: str,
    caption: str,
    score: float,
    app: str,
) -> dict:
    return {
        "title": title,
        "caption": caption,
        "score": score,
        "app": app,
    }


def test_content_policy_omits_unrequested_metadata() -> None:
    required = (
        "begin directly with the requested visible content",
        "Do not introduce it with the capture date",
        "application",
        "file extension",
        "unless the user asked for that metadata",
    )

    for phrase in required:
        assert phrase in SYSTEM_QA


def test_content_is_not_forced_into_tiny_summary() -> None:
    assert (
        "Do not reduce it to a tiny summary"
        in SYSTEM_QA
    )
    assert (
        "Summarize only when the user explicitly asks"
        in SYSTEM_QA
    )


def test_metadata_only_answers_only_requested_fields() -> None:
    assert (
        "For a metadata-only request"
        in SYSTEM_QA
    )
    assert (
        "answer only the requested fields"
        in SYSTEM_QA
    )


def test_violet_and_sapphire_cannot_be_substituted() -> None:
    assert (
        "do not substitute Sapphire Orbit for Violet Compass"
        in SYSTEM_QA
    )


def test_spoken_answers_allow_substantial_content() -> None:
    answer = " ".join(
        f"word{index}"
        for index in range(70)
    )

    spoken = _spoken_answer(answer)

    assert len(spoken) > 280
    assert len(spoken) <= 900


def test_observed_stt_rendering_matches_violet_title() -> None:
    strength = _title_match_strength(
        (
            "Tell me the content of file "
            "while it compares seven three one nine"
        ),
        "Violet Compass 7319.txt",
    )

    assert strength >= 2


def test_violet_document_beats_sapphire_and_safari() -> None:
    violet = _hit(
        "Violet Compass 7319.txt",
        (
            "This older document memory contains substantial "
            "relevant visible content that can answer the "
            "requested question directly and faithfully."
        ),
        0.46,
        "TextEdit",
    )
    sapphire = _hit(
        "Sapphire Orbit 2047 Capture Test.txt",
        (
            "This is substantial but belongs to a different "
            "document and must not replace Violet Compass."
        ),
        0.59,
        "TextEdit",
    )
    safari = _hit(
        "Arena | Benchmark & Compare the Best AI Models",
        (
            "A webpage diagnostic mentions Violet Compass 7319 "
            "but is not the genuinely titled document."
        ),
        0.71,
        "Safari",
    )

    ranked = _rerank_content_title_hits(
        (
            "What did the file while it compares "
            "7-3-1-9 say?"
        ),
        [safari, sapphire, violet],
    )

    assert ranked[0] is violet
