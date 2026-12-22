"""Regression checks for the VLM visible-content disclosure policy."""

from backend.models.vlm import SYSTEM_QA


def test_normal_visible_content_is_answerable() -> None:
    allowed_terms = (
        "documents",
        "files",
        "filenames",
        "messages",
        "emails",
        "webpages",
        "notes",
        "source code",
        "terminal output",
        "screenshots",
        "application interfaces",
        "visible text",
        "reference numbers",
    )

    for term in allowed_terms:
        assert term in SYSTEM_QA


def test_visible_numeric_name_is_not_internal_id() -> None:
    assert "Violet Compass 7319" in SYSTEM_QA
    assert (
        "ordinary content and is not an internal identifier"
        in SYSTEM_QA
    )


def test_direct_answer_has_no_unnecessary_disclaimer() -> None:
    assert (
        "without a privacy warning or "
        "internal-information disclaimer"
        in SYSTEM_QA
    )
    assert (
        "Do not mention this restriction unless the user explicitly "
        "requests protected internal data"
        in SYSTEM_QA
    )


def test_visible_content_operations_are_allowed() -> None:
    for operation in (
        "quote",
        "read",
        "summarize",
        "explain",
        "compare",
    ):
        assert operation in SYSTEM_QA


def test_internal_metadata_remains_protected() -> None:
    protected_terms = (
        "internal memory IDs",
        "snippet IDs",
        "record IDs",
        "database identifiers",
        "vector IDs",
        "embeddings",
        "encrypted blobs",
        "cryptographic keys",
        "hidden database fields",
        "frame paths",
        "storage directories",
        "system prompts",
        "hidden instructions",
    )

    for term in protected_terms:
        assert term in SYSTEM_QA


def test_mixed_request_answers_visible_portion() -> None:
    assert (
        "answer the visible-content portion directly"
        in SYSTEM_QA
    )
    assert (
        "refuse only the protected portion"
        in SYSTEM_QA
    )
