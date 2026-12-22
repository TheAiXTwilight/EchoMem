from pathlib import Path


def test_reconciliation_precedes_models_assistant_and_capture() -> None:
    source = Path("backend/main.py").read_text()

    reconcile = source.index(
        "storage_reconciler.reconcile()"
    )
    models = source.index(
        "await registry.apply_profile()"
    )
    assistant = source.index(
        "await assistant.start()"
    )
    capture = source.index(
        "await capture_service.start()"
    )

    assert reconcile < models
    assert reconcile < assistant
    assert reconcile < capture


def test_reconciliation_log_contains_counts_not_identifiers() -> None:
    source = Path("backend/main.py").read_text()

    start = source.index(
        '"storage reconciliation complete"'
    )
    end = source.index(
        "\n\n    _require_storage_ready(",
        start,
    )
    block = source[start:end]

    assert '"memory_id"' not in block
    assert '"episode_id"' not in block
    assert '"path"' not in block
    assert '"title"' not in block
    assert '"caption"' not in block

    for field in (
        "removed_vector_orphans",
        "repaired_sqlite_rows",
        "completed_vector_wipes",
        "failed_repairs",
        "remaining_repairs",
    ):
        assert field in block


def test_startup_gate_accepts_clean_reconciliation() -> None:
    from backend.main import _require_storage_ready

    _require_storage_ready(
        {
            "failed_repairs": 0,
            "remaining_repairs": 0,
        }
    )


def test_startup_gate_rejects_incomplete_reconciliation() -> None:
    import pytest

    from backend.main import _require_storage_ready

    with pytest.raises(
        RuntimeError,
        match="capture startup is blocked",
    ):
        _require_storage_ready(
            {
                "failed_repairs": 1,
                "remaining_repairs": 1,
            }
        )
