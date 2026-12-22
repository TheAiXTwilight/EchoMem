"""Content requests prefer substantial genuine-title evidence."""

from __future__ import annotations

from backend.retrieval.retriever import (
    _is_content_request,
    _normalise_spoken_digits,
    _rerank_content_title_hits,
    _title_match_strength,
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


def test_spoken_digit_sequence_is_normalised() -> None:
    assert (
        _normalise_spoken_digits(
            "Violet Compass 7-3-1-9"
        )
        == "violet compass 7319"
    )
    assert (
        _normalise_spoken_digits(
            "Violet Compass 7 3 1 9"
        )
        == "violet compass 7319"
    )


def test_content_requests_are_bounded_by_intent() -> None:
    assert _is_content_request(
        "What did this file say?"
    )
    assert _is_content_request(
        "Tell me the content of the document"
    )
    assert not _is_content_request(
        "What is my latest memory?"
    )


def test_numeric_title_anchor_survives_stt_error() -> None:
    strength = _title_match_strength(
        (
            "What did the text edit document "
            "while it compares 7-3-1-9 say?"
        ),
        "Violet Compass 7319.txt",
    )

    assert strength >= 3


def test_substantial_duplicate_beats_new_sparse_duplicate() -> None:
    sparse = _hit(
        "Violet Compass 7319.txt",
        "TextEdit Violet Compass 7319 short fragment",
        0.72,
        "TextEdit",
    )
    substantial = _hit(
        "Violet Compass 7319.txt",
        (
            "This is a substantial remembered document caption "
            "containing enough visible words to answer the user's "
            "question accurately from retrieved evidence."
        ),
        0.46,
        "TextEdit",
    )

    ranked = _rerank_content_title_hits(
        (
            "What did the TextEdit document "
            "Violet Compass 7-3-1-9 say?"
        ),
        [sparse, substantial],
    )

    assert ranked[0] is substantial
    assert ranked[1] is sparse


def test_real_title_beats_unrelated_caption_mention() -> None:
    document = _hit(
        "Violet Compass 7319.txt",
        (
            "The remembered document contains sufficient visible "
            "content for a grounded response to the user."
        ),
        0.47,
        "TextEdit",
    )
    safari = _hit(
        "Arena | Benchmark & Compare the Best AI Models",
        (
            "A diagnostic webpage happens to mention "
            "Violet Compass 7319 many times."
        ),
        0.60,
        "Safari",
    )
    terminal = _hit(
        "EchoMem — Python scripts/run_all.py",
        (
            "Terminal diagnostic output mentions "
            "Violet Compass 7319."
        ),
        0.58,
        "Terminal",
    )

    ranked = _rerank_content_title_hits(
        "Tell me the content of Violet Compass 7319",
        [safari, terminal, document],
    )

    assert ranked[0] is document


def test_non_content_queries_keep_existing_order() -> None:
    first = _hit(
        "Recent item",
        "short",
        0.8,
        "Safari",
    )
    second = _hit(
        "Older item",
        "longer evidence",
        0.5,
        "TextEdit",
    )

    ranked = _rerank_content_title_hits(
        "What is my latest memory?",
        [first, second],
    )

    assert ranked == [first, second]
