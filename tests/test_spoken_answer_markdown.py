"""TTS receives natural speech rather than Markdown punctuation."""

from backend.services.assistant import (
    _spoken_answer,
)


def test_bold_markdown_is_not_spoken() -> None:
    assert _spoken_answer(
        "**I am EchoMem.** I help recall screen memories."
    ) == (
        "I am EchoMem. I help recall screen memories."
    )


def test_italic_markdown_is_not_spoken() -> None:
    assert _spoken_answer(
        "*Important:* this is retrieved evidence."
    ) == (
        "Important: this is retrieved evidence."
    )


def test_heading_and_list_markers_are_removed() -> None:
    answer = """## What I do

- Recall visible information
- Answer grounded questions
"""

    spoken = _spoken_answer(answer)

    assert spoken == (
        "What I do Recall visible information "
        "Answer grounded questions"
    )
    assert "#" not in spoken
    assert "*" not in spoken


def test_markdown_link_speaks_only_label() -> None:
    assert _spoken_answer(
        "Open [EchoMem documentation](https://example.invalid/docs)."
    ) == "Open EchoMem documentation."


def test_original_content_length_behavior_remains() -> None:
    answer = " ".join(
        f"word{index}"
        for index in range(70)
    )

    spoken = _spoken_answer(answer)

    assert len(spoken) > 280
    assert len(spoken) <= 900
