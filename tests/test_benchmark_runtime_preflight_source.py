"""Benchmark scores require a live, unlocked, ready EchoMem runtime."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (
    ROOT
    / "benchmarks"
    / "run_benchmark.py"
).read_text(
    encoding="utf-8",
    errors="strict",
)


def test_runner_requires_runtime_preflight() -> None:
    assert "def require_runtime_ready(" in SOURCE
    assert "require_runtime_ready(client)" in SOURCE


def test_runner_requires_unlocked_vault() -> None:
    assert 'client.get("/api/unlock/status")' in SOURCE
    assert '"vault_unlocked"' in SOURCE


def test_runner_requires_ollama_and_models() -> None:
    assert '"ollama_reachable"' in SOURCE
    assert '"embedding_model_available"' in SOURCE
    assert '"answer_model_available"' in SOURCE


def test_runner_requires_visible_memories() -> None:
    assert '"memories_available"' in SOURCE
    assert "memory_count > 0" in SOURCE
