from __future__ import annotations

from backend.services.episode_builder import (
    EpisodePlanner,
    classify_content_type,
)


def _memory(
    memory_id: str,
    ts: float,
    *,
    day: str = "2026-01-01",
    app: str = "Safari",
    title: str = "Example",
    sensitive: int = 0,
    dropped: int = 0,
) -> dict:
    return {
        "id": memory_id,
        "ts": ts,
        "day": day,
        "app": app,
        "title": title,
        "sensitive": sensitive,
        "dropped": dropped,
    }


def test_content_type_classification() -> None:
    cases = {
        "Safari": "browsing",
        "Google Chrome": "browsing",
        "Firefox": "browsing",
        "Microsoft Edge": "browsing",
        "Messages": "chat",
        "WhatsApp": "chat",
        "Slack": "chat",
        "Discord": "chat",
        "Mail": "email",
        "Microsoft Outlook": "email",
        "Visual Studio Code": "code",
        "VS Code": "code",
        "Xcode": "code",
        "PyCharm": "code",
        "Terminal": "terminal",
        "iTerm2": "terminal",
        "PowerShell": "terminal",
        "Microsoft Word": "document",
        "Pages": "document",
        "Preview": "document",
        "Unknown Application": "other",
    }

    for app, expected in cases.items():
        assert classify_content_type(app) == expected


def test_same_browser_within_gap_forms_one_episode() -> None:
    planner = EpisodePlanner(max_gap_s=300.0)

    episodes = planner.plan(
        [
            _memory("m1", 1000.0, title="First article"),
            _memory("m2", 1100.0, title="Second article"),
            _memory("m3", 1200.0, title="Search results"),
        ]
    )

    assert len(episodes) == 1
    assert episodes[0].content_type == "browsing"
    assert episodes[0].memory_ids == ("m1", "m2", "m3")
    assert episodes[0].started_ts == 1000.0
    assert episodes[0].ended_ts == 1200.0


def test_gap_starts_a_new_episode() -> None:
    planner = EpisodePlanner(max_gap_s=300.0)

    episodes = planner.plan(
        [
            _memory("m1", 1000.0),
            _memory("m2", 1300.0),
            _memory("m3", 1600.1),
        ]
    )

    assert len(episodes) == 2
    assert episodes[0].memory_ids == ("m1", "m2")
    assert episodes[1].memory_ids == ("m3",)


def test_application_switch_starts_a_new_episode() -> None:
    planner = EpisodePlanner(max_gap_s=300.0)

    episodes = planner.plan(
        [
            _memory("m1", 1000.0, app="Safari"),
            _memory("m2", 1010.0, app="Terminal"),
            _memory("m3", 1020.0, app="Safari"),
        ]
    )

    assert [episode.memory_ids for episode in episodes] == [
        ("m1",),
        ("m2",),
        ("m3",),
    ]


def test_day_boundary_starts_a_new_episode() -> None:
    planner = EpisodePlanner(max_gap_s=300.0)

    episodes = planner.plan(
        [
            _memory(
                "m1",
                1000.0,
                day="2026-01-01",
            ),
            _memory(
                "m2",
                1010.0,
                day="2026-01-02",
            ),
        ]
    )

    assert len(episodes) == 2


def test_chat_window_title_is_a_continuity_boundary() -> None:
    planner = EpisodePlanner(max_gap_s=300.0)

    episodes = planner.plan(
        [
            _memory(
                "m1",
                1000.0,
                app="Messages",
                title="Alice",
            ),
            _memory(
                "m2",
                1010.0,
                app="Messages",
                title="Alice",
            ),
            _memory(
                "m3",
                1020.0,
                app="Messages",
                title="Bob",
            ),
        ]
    )

    assert [episode.memory_ids for episode in episodes] == [
        ("m1", "m2"),
        ("m3",),
    ]


def test_code_and_document_titles_are_continuity_boundaries() -> None:
    planner = EpisodePlanner(max_gap_s=300.0)

    code = planner.plan(
        [
            _memory(
                "m1",
                1000.0,
                app="Visual Studio Code",
                title="main.py",
            ),
            _memory(
                "m2",
                1010.0,
                app="Visual Studio Code",
                title="README.md",
            ),
        ]
    )
    documents = planner.plan(
        [
            _memory(
                "m3",
                1000.0,
                app="Microsoft Word",
                title="Report.docx",
            ),
            _memory(
                "m4",
                1010.0,
                app="Microsoft Word",
                title="Notes.docx",
            ),
        ]
    )

    assert len(code) == 2
    assert len(documents) == 2


def test_terminal_title_changes_do_not_split_active_work() -> None:
    planner = EpisodePlanner(max_gap_s=300.0)

    episodes = planner.plan(
        [
            _memory(
                "m1",
                1000.0,
                app="Terminal",
                title="project",
            ),
            _memory(
                "m2",
                1010.0,
                app="Terminal",
                title="pytest",
            ),
        ]
    )

    assert len(episodes) == 1
    assert episodes[0].memory_ids == ("m1", "m2")


def test_dropped_and_sensitive_memories_are_excluded() -> None:
    planner = EpisodePlanner(max_gap_s=300.0)

    episodes = planner.plan(
        [
            _memory("safe", 1000.0),
            _memory(
                "dropped",
                1010.0,
                dropped=1,
                sensitive=1,
            ),
            _memory(
                "sensitive",
                1020.0,
                sensitive=1,
            ),
        ]
    )

    assert len(episodes) == 1
    assert episodes[0].memory_ids == ("safe",)


def test_input_is_sorted_deterministically() -> None:
    planner = EpisodePlanner(max_gap_s=300.0)

    episodes = planner.plan(
        [
            _memory("m3", 1020.0),
            _memory("m1", 1000.0),
            _memory("m2", 1010.0),
        ]
    )

    assert episodes[0].memory_ids == ("m1", "m2", "m3")


def test_repeated_planning_is_idempotent() -> None:
    planner = EpisodePlanner(max_gap_s=300.0)
    rows = [
        _memory("m1", 1000.0),
        _memory("m2", 1010.0),
    ]

    first = planner.plan(rows)
    second = planner.plan(rows)

    assert first == second
    assert first[0].episode_id == second[0].episode_id


def test_duplicate_memory_ids_are_rejected() -> None:
    planner = EpisodePlanner()

    try:
        planner.plan(
            [
                _memory("duplicate", 1000.0),
                _memory("duplicate", 1010.0),
            ]
        )
    except ValueError as exc:
        assert "duplicate memory id" in str(exc)
    else:
        raise AssertionError("duplicate memory IDs were accepted")


def test_episode_id_remains_stable_when_episode_grows() -> None:
    planner = EpisodePlanner(max_gap_s=300.0)

    initial = planner.plan(
        [
            _memory("m1", 1000.0),
            _memory("m2", 1010.0),
        ]
    )
    extended = planner.plan(
        [
            _memory("m1", 1000.0),
            _memory("m2", 1010.0),
            _memory("m3", 1020.0),
        ]
    )

    assert initial[0].episode_id == extended[0].episode_id
    assert extended[0].memory_ids == ("m1", "m2", "m3")
