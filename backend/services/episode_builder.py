"""Deterministic episode planning for privacy-approved memories.

This module performs no database, vault, model, vector, or network operation.
It groups retained captures only from metadata already present in SQLite.
"""

from __future__ import annotations

import hashlib
import unicodedata
from dataclasses import dataclass
from typing import Any, Iterable


_BROWSER_APPS = (
    "safari",
    "chrome",
    "chromium",
    "firefox",
    "edge",
    "brave",
    "opera",
    "vivaldi",
)

_CHAT_APPS = (
    "messages",
    "imessage",
    "whatsapp",
    "signal",
    "telegram",
    "slack",
    "discord",
    "teams",
    "messenger",
)

_EMAIL_APPS = (
    "mail",
    "outlook",
    "thunderbird",
    "gmail",
)

_CODE_APPS = (
    "visual studio code",
    "vs code",
    "vscode",
    "xcode",
    "pycharm",
    "intellij",
    "webstorm",
    "sublime text",
    "zed",
    "cursor",
    "android studio",
)

_TERMINAL_APPS = (
    "terminal",
    "iterm",
    "iterm2",
    "powershell",
    "command prompt",
    "windows terminal",
    "konsole",
    "gnome terminal",
    "alacritty",
    "kitty",
    "warp",
)

_DOCUMENT_APPS = (
    "microsoft word",
    "word",
    "pages",
    "libreoffice writer",
    "openoffice writer",
    "preview",
    "adobe acrobat",
    "acrobat reader",
    "notepad",
    "textedit",
)


@dataclass(frozen=True, slots=True)
class PlannedEpisode:
    episode_id: str
    started_ts: float
    ended_ts: float
    day: str
    app: str
    content_type: str
    title: str
    memory_ids: tuple[str, ...]
    confidence: float


@dataclass(frozen=True, slots=True)
class _Candidate:
    memory_id: str
    ts: float
    day: str
    app: str
    title: str
    content_type: str


def _normalise(value: Any) -> str:
    text = unicodedata.normalize(
        "NFKC",
        str(value or ""),
    )
    return " ".join(text.casefold().split())


def _matches_app(app: str, candidates: tuple[str, ...]) -> bool:
    normalised = _normalise(app)
    return any(
        normalised == candidate
        or normalised.startswith(candidate + " ")
        or normalised.endswith(" " + candidate)
        for candidate in candidates
    )


def classify_content_type(app: str) -> str:
    """Classify only from the foreground application name."""
    if _matches_app(app, _BROWSER_APPS):
        return "browsing"
    if _matches_app(app, _CHAT_APPS):
        return "chat"
    if _matches_app(app, _EMAIL_APPS):
        return "email"
    if _matches_app(app, _CODE_APPS):
        return "code"
    if _matches_app(app, _TERMINAL_APPS):
        return "terminal"
    if _matches_app(app, _DOCUMENT_APPS):
        return "document"
    return "other"


class EpisodePlanner:
    """Group retained captures using conservative continuity rules."""

    def __init__(self, max_gap_s: float = 300.0) -> None:
        if max_gap_s <= 0:
            raise ValueError("max_gap_s must be positive")
        self.max_gap_s = float(max_gap_s)

    def plan(
        self,
        memories: Iterable[dict[str, Any]],
    ) -> list[PlannedEpisode]:
        candidates = self._prepare(memories)
        if not candidates:
            return []

        groups: list[list[_Candidate]] = []

        for candidate in candidates:
            if not groups:
                groups.append([candidate])
                continue

            previous = groups[-1][-1]
            if self._continues(previous, candidate):
                groups[-1].append(candidate)
            else:
                groups.append([candidate])

        return [
            self._build_episode(group)
            for group in groups
        ]

    def _prepare(
        self,
        memories: Iterable[dict[str, Any]],
    ) -> list[_Candidate]:
        candidates: list[_Candidate] = []
        seen: set[str] = set()

        for row in memories:
            memory_id = str(row.get("id") or "").strip()
            if not memory_id:
                raise ValueError("memory id must not be empty")
            if memory_id in seen:
                raise ValueError(
                    f"duplicate memory id: {memory_id}"
                )
            seen.add(memory_id)

            if bool(row.get("dropped")) or bool(row.get("sensitive")):
                continue

            ts = float(row["ts"])
            day = str(row.get("day") or "").strip()
            app = str(row.get("app") or "").strip()
            title = str(row.get("title") or "").strip()

            if not day:
                raise ValueError(
                    f"memory {memory_id} has no day"
                )

            candidates.append(
                _Candidate(
                    memory_id=memory_id,
                    ts=ts,
                    day=day,
                    app=app,
                    title=title,
                    content_type=classify_content_type(app),
                )
            )

        return sorted(
            candidates,
            key=lambda item: (
                item.ts,
                item.memory_id,
            ),
        )

    def _continues(
        self,
        previous: _Candidate,
        current: _Candidate,
    ) -> bool:
        if current.day != previous.day:
            return False
        if current.ts - previous.ts > self.max_gap_s:
            return False
        if current.ts < previous.ts:
            return False
        if _normalise(current.app) != _normalise(previous.app):
            return False
        if current.content_type != previous.content_type:
            return False

        # These applications expose a useful conversation, file, or document
        # boundary in the foreground title. Browser and terminal titles change
        # routinely during one continuous activity, so title changes alone do
        # not split those episodes.
        if current.content_type in {
            "chat",
            "email",
            "code",
            "document",
            "other",
        }:
            previous_title = _normalise(previous.title)
            current_title = _normalise(current.title)
            if (
                previous_title
                and current_title
                and previous_title != current_title
            ):
                return False

        return True

    def _build_episode(
        self,
        group: list[_Candidate],
    ) -> PlannedEpisode:
        first = group[0]
        last = group[-1]

        # The first retained memory anchors episode identity. Later captures
        # may extend the episode without changing its identifier.
        digest_input = (
            "echomem-episode-v1\x00"
            + first.memory_id
        ).encode("utf-8")
        episode_id = (
            "episode-"
            + hashlib.sha256(digest_input).hexdigest()[:32]
        )

        return PlannedEpisode(
            episode_id=episode_id,
            started_ts=first.ts,
            ended_ts=last.ts,
            day=first.day,
            app=first.app,
            content_type=first.content_type,
            title=first.title,
            memory_ids=tuple(
                item.memory_id for item in group
            ),
            confidence=self._confidence(group),
        )

    @staticmethod
    def _confidence(group: list[_Candidate]) -> float:
        if len(group) == 1:
            return 0.60

        content_type = group[0].content_type
        if content_type in {
            "chat",
            "email",
            "code",
            "document",
        }:
            return 0.90
        if content_type in {
            "browsing",
            "terminal",
        }:
            return 0.80
        return 0.70




class EpisodePersister:
    """Validate and encrypt planned episodes before persistence."""

    def __init__(
        self,
        *,
        database: Any,
        vault: Any,
    ) -> None:
        self._database = database
        self._vault = vault

    def prepare(
        self,
        episode: PlannedEpisode,
    ) -> tuple[
        dict[str, Any],
        list[tuple[str, int, float]],
    ]:
        """Revalidate members and return an encrypted write payload."""
        if not episode.memory_ids:
            raise ValueError(
                "episode must contain at least one memory"
            )

        members: list[tuple[str, int, float]] = []

        for sequence_number, memory_id in enumerate(
            episode.memory_ids
        ):
            record = self._database.get_memory(memory_id)
            if record is None:
                raise ValueError(
                    "episode references a missing memory"
                )
            if bool(record.get("dropped")) or bool(
                record.get("sensitive")
            ):
                raise ValueError(
                    "episode member is not privacy-approved"
                )

            members.append(
                (
                    memory_id,
                    sequence_number,
                    float(record["ts"]),
                )
            )

        title = episode.title.strip() or (
            f"{episode.content_type.title()} activity"
        )
        count = len(members)
        noun = "capture" if count == 1 else "captures"
        app = episode.app.strip() or "an application"
        summary = (
            f"{count} {episode.content_type} "
            f"{noun} in {app}."
        )

        title_blob = self._vault.encrypt_text(title)
        summary_blob = self._vault.encrypt_text(summary)

        row = {
            "id": episode.episode_id,
            "started_ts": float(episode.started_ts),
            "ended_ts": float(episode.ended_ts),
            "day": episode.day,
            "app": episode.app,
            "content_type": episode.content_type,
            "title_blob": title_blob,
            "summary_blob": summary_blob,
            "confidence": float(episode.confidence),
            "created_at": float(episode.started_ts),
            "updated_at": float(episode.ended_ts),
        }
        return row, members

    def persist(self, episode: PlannedEpisode) -> None:
        row, members = self.prepare(episode)
        self._database.persist_episode(
            row,
            members,
        )

class EpisodeCoordinator:
    """Hydrate encrypted SQLite metadata for deterministic planning."""

    def __init__(
        self,
        *,
        database: Any,
        vault: Any,
        max_gap_s: float = 300.0,
    ) -> None:
        self._database = database
        self._vault = vault
        self._planner = EpisodePlanner(
            max_gap_s=max_gap_s,
        )
        self._persister = EpisodePersister(
            database=database,
            vault=vault,
        )

    def rebuild_day(
        self,
        day: str,
    ) -> list[PlannedEpisode]:
        """Plan, encrypt, then atomically replace one day's episodes."""
        planned = self.plan_day(day)

        # Every member is revalidated and every blob is encrypted before the
        # existing day is deleted. Any failure leaves prior episodes intact.
        prepared = [
            self._persister.prepare(episode)
            for episode in planned
        ]

        self._database.replace_day_episodes(
            day=day,
            episodes=prepared,
        )
        return planned

    def plan_day(
        self,
        day: str,
    ) -> list[PlannedEpisode]:
        if not str(day or "").strip():
            raise ValueError("day must not be empty")

        rows = self._database.list_memories_for_episode_planning(
            day=day,
        )
        return self._plan_rows(rows)

    def plan_all(self) -> list[PlannedEpisode]:
        rows = self._database.list_memories_for_episode_planning()
        return self._plan_rows(rows)

    def _plan_rows(
        self,
        rows: list[dict[str, Any]],
    ) -> list[PlannedEpisode]:
        hydrated: list[dict[str, Any]] = []

        for row in rows:
            item = dict(row)
            blob = item.get("title_blob")

            if blob:
                item["title"] = self._vault.decrypt_text(
                    str(blob)
                )
            else:
                # Compatibility for an interrupted legacy backfill. New writes
                # and completed migrations keep this field empty.
                item["title"] = str(
                    item.get("title") or ""
                )

            hydrated.append(item)

        return self._planner.plan(hydrated)
