"""Final benchmark uses exact Ollama metrics and path classification."""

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


def test_cases_request_generative_content() -> None:
    assert "provide a detailed grounded" in SOURCE
    assert '"metadata only."' in SOURCE
    assert '"description of its content.' in SOURCE


def test_sample_records_engine_and_exact_counters() -> None:
    assert "engine: str | None" in SOURCE
    assert "generative: bool" in SOURCE
    assert "eval_count: int | None" in SOURCE
    assert "eval_duration_ns: int | None" in SOURCE


def test_throughput_uses_ollama_tokenizer_counters() -> None:
    assert "eval_count" in SOURCE
    assert "eval_duration_ns" in SOURCE
    assert "/ 1_000_000_000" in SOURCE
    assert "if sample.generative" in SOURCE


def test_deterministic_cases_do_not_supply_ttft_or_tps() -> None:
    assert "if generative" in SOURCE
    assert "else None" in SOURCE
    assert "generative_samples" in SOURCE
    assert "deterministic_samples" in SOURCE


def test_exports_remain_content_free() -> None:
    start = SOURCE.index(
        "def sample_dict("
    )
    end = SOURCE.index(
        "\ndef main()",
        start,
    )
    block = SOURCE[start:end]

    assert '"query"' not in block
    assert '"answer"' not in block
    assert '"expected_app"' not in block
    assert '"expected_day"' not in block
    assert '"expected_title"' not in block
