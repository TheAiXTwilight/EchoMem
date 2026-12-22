"""Automatic benchmarks use privacy-safe title-aware ground truth."""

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


def test_preflight_uses_actual_memory_total() -> None:
    assert '"/api/memory/stats"' in SOURCE
    assert "stats_response = client.get(" in SOURCE
    assert "memory_stats = stats_response.json()" in SOURCE
    assert '"total"' in SOURCE


def test_cases_use_unique_app_day_title_groups() -> None:
    assert "used_groups" in SOURCE
    assert "normalized_group" in SOURCE
    assert '"expected_title": title' in SOURCE
    assert "application/day/title groups" in SOURCE


def test_recall_at_five_requires_title_when_available() -> None:
    assert 'expected_title = case.get(' in SOURCE
    assert "not expected_title" in SOURCE
    assert "source_title" in SOURCE
    assert "for source in sources[:5]" in SOURCE


def test_private_case_material_is_not_exported() -> None:
    start = SOURCE.index(
        "def sample_dict("
    )
    end = SOURCE.index(
        "\ndef main()",
        start,
    )
    block = SOURCE[start:end]

    assert '"query"' not in block
    assert '"expected_app"' not in block
    assert '"expected_day"' not in block
    assert '"expected_title"' not in block
