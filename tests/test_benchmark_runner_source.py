"""Static safety and privacy checks for the automatic benchmark runner."""

from __future__ import annotations

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "benchmarks" / "run_benchmark.py"
SOURCE = RUNNER.read_text(
    encoding="utf-8",
    errors="strict",
)
TREE = ast.parse(SOURCE)


def test_runner_uses_public_memory_endpoint() -> None:
    assert '"/api/memory"' in SOURCE
    assert '"/api/chat/stream"' in SOURCE


def test_runner_uses_public_app_day_ground_truth() -> None:
    assert '"expected_app": app' in SOURCE
    assert '"expected_day": day' in SOURCE
    assert 'source.get("app", "")' in SOURCE
    assert 'source.get("day", "")' in SOURCE


def test_runner_does_not_read_encrypted_storage_fields() -> None:
    forbidden = (
        'record.get("text_blob"',
        'record.get("title_blob"',
        'record["text_blob"]',
        'record["title_blob"]',
    )

    for token in forbidden:
        assert token not in SOURCE


def test_runner_does_not_export_queries() -> None:
    start = SOURCE.index(
        "def sample_dict("
    )
    end = SOURCE.index(
        "\ndef main()",
        start,
    )
    sample_block = SOURCE[start:end]

    assert '"query"' not in sample_block
    assert '"expected_app"' not in sample_block
    assert '"expected_day"' not in sample_block


def test_runner_exports_selected_six_metrics() -> None:
    required = (
        "end_to_end_latency_ms",
        "time_to_first_token_ms",
        "peak_total_memory_mb",
        "tokens_per_second",
        "task_success_rate_percent",
        "retrieval_recall_at_5_percent",
    )

    for metric in required:
        assert metric in SOURCE
