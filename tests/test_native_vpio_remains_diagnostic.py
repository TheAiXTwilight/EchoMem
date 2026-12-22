"""Native VPIO failed physical candidate safety and remains diagnostic-only."""

from __future__ import annotations

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
HARNESS = ROOT / "tools" / "vpio_acoustic_harness.c"


FORBIDDEN_NATIVE_TOKENS = (
    "vpio_acoustic_harness",
    "native_vpio",
    "VoiceProcessingIO",
    "kAudioUnitSubType_VoiceProcessingIO",
)


def _backend_sources() -> dict[Path, str]:
    return {
        path: path.read_text(
            encoding="utf-8",
            errors="strict",
        )
        for path in BACKEND.rglob("*.py")
    }


def test_native_vpio_harness_exists_only_as_tool() -> None:
    assert HARNESS.is_file()

    source = HARNESS.read_text(
        encoding="utf-8",
        errors="strict",
    )

    assert "kAudioUnitSubType_VoiceProcessingIO" in source
    assert "interrupt_capable: False" in source
    assert "interrupt_capable: True" not in source


def test_backend_does_not_reference_native_harness() -> None:
    for path, source in _backend_sources().items():
        for token in FORBIDDEN_NATIVE_TOKENS:
            assert token not in source, (
                f"{path} references diagnostic-only "
                f"native token {token!r}"
            )


def test_backend_has_no_subprocess_launch_of_tools() -> None:
    for path, source in _backend_sources().items():
        tree = ast.parse(source)

        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue

            serialized = ast.dump(
                node,
                include_attributes=False,
            )

            assert "vpio_acoustic_harness" not in serialized, (
                f"{path} launches the diagnostic harness"
            )


def test_backend_has_no_automatic_player_stop() -> None:
    for path, source in _backend_sources().items():
        tree = ast.parse(source)

        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue

            function = node.func

            is_player_stop = (
                isinstance(function, ast.Attribute)
                and function.attr == "stop"
                and isinstance(
                    function.value,
                    ast.Name,
                )
                and function.value.id == "player"
            )

            assert not is_player_stop, (
                f"{path} contains automatic player.stop()"
            )


def test_interrupt_capable_is_never_true() -> None:
    for path, source in _backend_sources().items():
        tree = ast.parse(source)

        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue

            for key, value in zip(
                node.keys,
                node.values,
            ):
                if not (
                    isinstance(key, ast.Constant)
                    and key.value == "interrupt_capable"
                ):
                    continue

                assert (
                    isinstance(value, ast.Constant)
                    and value.value is False
                ), (
                    f"{path} makes interruption capable"
                )
