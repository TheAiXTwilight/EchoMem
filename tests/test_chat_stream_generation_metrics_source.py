"""Ollama generation counters reach the SSE done event safely."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]

OLLAMA = (
    ROOT
    / "backend"
    / "models"
    / "ollama.py"
).read_text(
    encoding="utf-8",
    errors="strict",
)

VLM = (
    ROOT
    / "backend"
    / "models"
    / "vlm.py"
).read_text(
    encoding="utf-8",
    errors="strict",
)

ROUTE = (
    ROOT
    / "backend"
    / "api"
    / "routes_chat.py"
).read_text(
    encoding="utf-8",
    errors="strict",
)


def test_ollama_captures_numeric_generation_metrics() -> None:
    assert 'metrics: dict[str, int] | None = None' in OLLAMA
    assert '"eval_count"' in OLLAMA
    assert '"eval_duration_ns"' in OLLAMA
    assert '"eval_duration"' in OLLAMA
    assert "eval_duration = chunk.get(" in OLLAMA


def test_vlm_passes_metrics_sink_to_ollama() -> None:
    assert 'metrics: dict[str, int] | None = None' in VLM
    assert "metrics=metrics" in VLM


def test_stream_route_exposes_generation_metrics() -> None:
    assert "generation_metrics: dict[str, int] = {}" in ROUTE
    assert "metrics=generation_metrics" in ROUTE
    assert '"eval_count": generation_metrics.get(' in ROUTE
    assert '"eval_duration_ns": generation_metrics.get(' in ROUTE


def test_metrics_are_only_numeric_not_content() -> None:
    start = ROUTE.index(
        '"eval_count": generation_metrics.get('
    )
    block = ROUTE[start:start + 350]

    assert '"query"' not in block
    assert '"prompt"' not in block
    assert '"context"' not in block
    assert '"sources"' not in block
