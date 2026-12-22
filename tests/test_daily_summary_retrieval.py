from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from backend.retrieval.daily_summary_answers import (
    deterministic_summary_answer,
)
from backend.retrieval.daily_summary_retriever import (
    DailySummaryRetriever,
)
from backend.storage.crypto import Vault
from backend.storage.db import Database


NOW = datetime(
    2026,
    12,
    16,
    15,
    30,
    tzinfo=ZoneInfo("Asia/Kolkata"),
)
PASSWORD = "correct horse battery staple"


def _components(tmp_path: Path):
    database = Database(tmp_path / "test.db")
    vault = Vault(
        path=tmp_path / "vault.json",
        iterations=10_000,
    )
    vault.initialise(PASSWORD)
    retriever = DailySummaryRetriever(
        database=database,
        vault=vault,
    )
    return database, vault, retriever


def _summary(
    database: Database,
    vault: Vault,
    *,
    day: str,
    category: str,
    episodes: int,
    memories: int,
) -> None:
    database.upsert_daily_summary(
        day=day,
        category=category,
        summary_blob=vault.encrypt_text(
            f"{episodes} {category} episodes."
        ),
        episode_count=episodes,
        memory_count=memories,
        created_at=1000.0,
        updated_at=1000.0,
    )


def test_month_overview_uses_summary_range(
    tmp_path: Path,
) -> None:
    database, vault, retriever = _components(tmp_path)

    _summary(
        database,
        vault,
        day="2026-12-01",
        category="browsing",
        episodes=2,
        memories=3,
    )
    _summary(
        database,
        vault,
        day="2026-12-10",
        category="terminal",
        episodes=1,
        memories=2,
    )

    result = retriever.search(
        "Summarize what I did this month",
        now=NOW,
    )
    answer = deterministic_summary_answer(result)

    assert result.applicable is True
    assert len(result.hits) == 2
    assert answer is not None
    assert "2 browsing episodes" in answer[0]
    assert "1 terminal episode" in answer[0]


def test_category_overview_filters_summaries(
    tmp_path: Path,
) -> None:
    database, vault, retriever = _components(tmp_path)

    _summary(
        database,
        vault,
        day="2026-12-10",
        category="browsing",
        episodes=2,
        memories=3,
    )
    _summary(
        database,
        vault,
        day="2026-12-10",
        category="terminal",
        episodes=4,
        memories=5,
    )

    result = retriever.search(
        "Summarize my browsing this month",
        now=NOW,
    )

    assert len(result.hits) == 1
    assert result.hits[0].category == "browsing"


def test_single_day_detail_does_not_use_daily_summary(
    tmp_path: Path,
) -> None:
    _, _, retriever = _components(tmp_path)

    result = retriever.search(
        "What was I browsing yesterday?",
        now=NOW,
    )

    assert result.applicable is False
    assert result.hits == ()
    assert deterministic_summary_answer(result) is None


def test_full_history_overview_without_date_is_supported(
    tmp_path: Path,
) -> None:
    database, vault, retriever = _components(tmp_path)

    _summary(
        database,
        vault,
        day="2026-01-01",
        category="document",
        episodes=1,
        memories=1,
    )
    _summary(
        database,
        vault,
        day="2026-12-01",
        category="document",
        episodes=2,
        memories=2,
    )

    result = retriever.search(
        "Give me an overview of my activity history",
        now=NOW,
    )
    answer = deterministic_summary_answer(result)

    assert result.applicable is True
    assert len(result.hits) == 2
    assert answer is not None
    assert "3 document episodes" in answer[0]
