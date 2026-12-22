"""Safety contract for experimental native VoiceProcessingIO work.

Native VPIO remains a diagnostic/observation path until physical acceptance
proves exact-zero silent candidates and repeatable double-talk detection.
"""

from __future__ import annotations

import ast
from pathlib import Path

from backend.audio.barge_in import barge_in
from backend.core.config import settings


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"


def _python_sources() -> dict[Path, str]:
    return {
        path: path.read_text(
            encoding="utf-8",
            errors="strict",
        )
        for path in BACKEND.rglob("*.py")
    }


def _calls_named(
    source: str,
    *,
    owner: str,
    method: str,
) -> list[ast.Call]:
    tree = ast.parse(source)
    matches: list[ast.Call] = []

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue

        function = node.func
        if not isinstance(function, ast.Attribute):
            continue
        if function.attr != method:
            continue

        value = function.value
        if (
            isinstance(value, ast.Name)
            and value.id == owner
        ):
            matches.append(node)

    return matches


def test_barge_in_remains_disabled_by_default() -> None:
    assert settings.barge_in_enabled is False


def test_runtime_remains_observation_only() -> None:
    status = barge_in.status()

    assert status["enabled"] is False
    assert status["armed"] is False
    assert status["interrupt_capable"] is False


def test_backend_has_no_automatic_player_stop_call() -> None:
    calls: list[tuple[Path, ast.Call]] = []

    for path, source in _python_sources().items():
        calls.extend(
            (path, call)
            for call in _calls_named(
                source,
                owner="player",
                method="stop",
            )
        )

    assert calls == []


def test_native_vpio_cannot_be_imported_by_assistant() -> None:
    assistant = (
        BACKEND
        / "services"
        / "assistant.py"
    ).read_text(
        encoding="utf-8",
        errors="strict",
    )

    forbidden = (
        "native_vpio",
        "vpio_native",
        "voice_processing_io",
        "VoiceProcessingIO",
        "kAudioUnitSubType_VoiceProcessingIO",
    )

    for token in forbidden:
        assert token not in assistant


def test_native_vpio_is_not_a_runtime_dependency() -> None:
    dependency_files = (
        ROOT / "requirements.txt",
        ROOT / "pyproject.toml",
    )

    for path in dependency_files:
        if not path.is_file():
            continue

        source = path.read_text(
            encoding="utf-8",
            errors="strict",
        ).lower()

        assert "pyaec" not in source
        assert "pyobjc" not in source


def test_custom_nlms_cannot_become_interrupt_capable() -> None:
    source = (
        BACKEND
        / "audio"
        / "barge_in.py"
    ).read_text(
        encoding="utf-8",
        errors="strict",
    )
    tree = ast.parse(source)

    interrupt_values: list[ast.expr] = []

    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue

        for key, value in zip(
            node.keys,
            node.values,
        ):
            if (
                isinstance(key, ast.Constant)
                and key.value == "interrupt_capable"
            ):
                interrupt_values.append(value)

    assert interrupt_values
    assert all(
        isinstance(value, ast.Constant)
        and value.value is False
        for value in interrupt_values
    )
