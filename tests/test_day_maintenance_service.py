from pathlib import Path

import pytest

from backend.services.day_maintenance import DayMaintenanceService
from backend.storage.crypto import Vault, VaultLockedError
from backend.storage.db import Database


PASSWORD = "correct horse battery staple"


class FakeEpisodes:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.days: list[str] = []

    def rebuild_day(self, day: str):
        self.days.append(day)
        if self.fail:
            raise RuntimeError("simulated rebuild failure")
        return {
            "day": day,
            "episodes": 0,
            "memberships": 0,
            "summary_categories": 0,
        }


def _components(
    tmp_path: Path,
    *,
    fail: bool = False,
):
    database = Database(tmp_path / "test.db")
    vault = Vault(
        path=tmp_path / "vault.json",
        iterations=10_000,
    )
    vault.initialise(PASSWORD)
    episodes = FakeEpisodes(fail=fail)
    service = DayMaintenanceService(
        database=database,
        vault=vault,
        episodes=episodes,
    )
    return database, vault, episodes, service


def test_pending_days_are_rebuilt_and_cleared(
    tmp_path: Path,
) -> None:
    database, _, episodes, service = _components(
        tmp_path
    )
    database.enqueue_day_maintenance(
        day="2026-01-01",
        reason="memory_deleted",
    )

    result = service.process_pending()

    assert result == {
        "queued": 1,
        "completed": 1,
        "failed": 0,
        "remaining": 0,
    }
    assert episodes.days == ["2026-01-01"]
    assert database.list_day_maintenance() == []


def test_failed_day_remains_queued(
    tmp_path: Path,
) -> None:
    database, _, _, service = _components(
        tmp_path,
        fail=True,
    )
    database.enqueue_day_maintenance(
        day="2026-01-01",
        reason="memory_deleted",
    )

    result = service.process_pending()
    row = database.list_day_maintenance()[0]

    assert result["failed"] == 1
    assert result["remaining"] == 1
    assert row["attempts"] == 1
    assert row["last_error"] == "RuntimeError"


def test_locked_vault_blocks_processing(
    tmp_path: Path,
) -> None:
    database, vault, episodes, service = _components(
        tmp_path
    )
    database.enqueue_day_maintenance(
        day="2026-01-01",
        reason="memory_deleted",
    )
    vault.lock()

    with pytest.raises(VaultLockedError):
        service.process_pending()

    assert episodes.days == []
    assert len(database.list_day_maintenance()) == 1
