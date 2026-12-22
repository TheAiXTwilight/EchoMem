"""Deterministic temporal routing for grounded memory retrieval."""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta


_WORD_NUMBERS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
    "thirty": 30,
    "sixty": 60,
    "ninety": 90,
}

_MONTHS = {
    name.casefold(): number
    for number, name in enumerate(
        calendar.month_name
    )
    if name
}
_MONTHS.update(
    {
        name.casefold(): number
        for number, name in enumerate(
            calendar.month_abbr
        )
        if name
    }
)


@dataclass(frozen=True, slots=True)
class TemporalScope:
    start_day: str | None
    end_day: str | None
    explicit: bool
    source: str | None = None


class TemporalPlanner:
    """Parse supported date language without invoking an LLM."""

    def parse(
        self,
        query: str,
        *,
        now: datetime | None = None,
    ) -> TemporalScope:
        moment = now or datetime.now().astimezone()
        today = moment.date()
        text = " ".join(
            str(query or "").casefold().split()
        )

        if not text:
            return self._full_history()

        explicit_range = self._explicit_range(
            text,
            today,
        )
        if explicit_range is not None:
            return explicit_range

        rolling_range = self._rolling_range(
            text,
            today,
        )
        if rolling_range is not None:
            return rolling_range

        relative_range = self._relative_range(
            text,
            today,
        )
        if relative_range is not None:
            return relative_range

        relative_day = self._relative_day(
            text,
            today,
        )
        if relative_day is not None:
            return relative_day

        if re.search(r"\btoday\b", text):
            return self._single(today, "today")

        if re.search(r"\byesterday\b", text):
            return self._single(
                today - timedelta(days=1),
                "yesterday",
            )

        if re.search(r"\bthis week\b", text):
            start = today - timedelta(
                days=today.weekday()
            )
            return self._range(
                start,
                today,
                "this_week",
            )

        if re.search(r"\blast week\b", text):
            this_week = today - timedelta(
                days=today.weekday()
            )
            return self._range(
                this_week - timedelta(days=7),
                this_week - timedelta(days=1),
                "last_week",
            )

        if re.search(r"\bthis month\b", text):
            return self._range(
                today.replace(day=1),
                today,
                "this_month",
            )

        if re.search(r"\blast month\b", text):
            first_this_month = today.replace(day=1)
            last_previous = (
                first_this_month
                - timedelta(days=1)
            )
            return self._range(
                last_previous.replace(day=1),
                last_previous,
                "last_month",
            )

        iso = re.search(
            r"\b(20\d{2})-(0[1-9]|1[0-2])-"
            r"(0[1-9]|[12]\d|3[01])\b",
            text,
        )
        if iso:
            parsed = self._safe_date(
                int(iso.group(1)),
                int(iso.group(2)),
                int(iso.group(3)),
            )
            if parsed is not None and parsed <= today:
                return self._single(
                    parsed,
                    "explicit_iso",
                )

        textual = re.search(
            r"\b("
            + "|".join(
                sorted(
                    (
                        re.escape(name)
                        for name in _MONTHS
                    ),
                    key=len,
                    reverse=True,
                )
            )
            + r")\s+([0-3]?\d)(?:st|nd|rd|th)?"
            + r"(?:,\s*|\s+)(20\d{2})\b",
            text,
        )
        if textual:
            parsed = self._safe_date(
                int(textual.group(3)),
                _MONTHS[textual.group(1)],
                int(textual.group(2)),
            )
            if parsed is not None and parsed <= today:
                return self._single(
                    parsed,
                    "explicit_text",
                )

        return self._full_history()

    def _explicit_range(
        self,
        text: str,
        today: date,
    ) -> TemporalScope | None:
        match = re.search(
            r"\b(?:from\s+)?"
            r"(20\d{2}-\d{2}-\d{2})"
            r"\s+(?:to|through|until)\s+"
            r"(20\d{2}-\d{2}-\d{2})\b",
            text,
        )
        if match is None:
            match = re.search(
                r"\bbetween\s+"
                r"(20\d{2}-\d{2}-\d{2})"
                r"\s+and\s+"
                r"(20\d{2}-\d{2}-\d{2})\b",
                text,
            )
        if match is None:
            return None

        first = self._iso_date(match.group(1))
        second = self._iso_date(match.group(2))
        if first is None or second is None:
            return None

        start = min(first, second)
        end = max(first, second)

        # Retrieval never treats future activity as retained evidence.
        if start > today or end > today:
            return None

        return self._range(
            start,
            end,
            "explicit_date_range",
        )

    def _rolling_range(
        self,
        text: str,
        today: date,
    ) -> TemporalScope | None:
        number = r"\d+|" + "|".join(
            sorted(
                _WORD_NUMBERS,
                key=len,
                reverse=True,
            )
        )
        match = re.search(
            rf"\b(?:past|last)\s+({number})\s+days?\b",
            text,
        )
        if match is None:
            return None

        count = self._number(match.group(1))
        if count is None or count < 1 or count > 3650:
            return None

        return self._range(
            today - timedelta(days=count - 1),
            today,
            "rolling_day_range",
        )

    @staticmethod
    def _iso_date(value: str) -> date | None:
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None

    def _relative_range(
        self,
        text: str,
        today: date,
    ) -> TemporalScope | None:
        number = r"\d+|" + "|".join(
            sorted(
                _WORD_NUMBERS,
                key=len,
                reverse=True,
            )
        )
        match = re.search(
            rf"\b({number})\s+or\s+({number})"
            rf"\s+days?\s+ago\b",
            text,
        )
        if not match:
            return None

        first = self._number(match.group(1))
        second = self._number(match.group(2))
        if first is None or second is None:
            return None

        newer_offset = min(first, second)
        older_offset = max(first, second)

        if newer_offset < 0 or older_offset > 3650:
            return None

        return self._range(
            today - timedelta(days=older_offset),
            today - timedelta(days=newer_offset),
            "relative_day_range",
        )

    def _relative_day(
        self,
        text: str,
        today: date,
    ) -> TemporalScope | None:
        number = r"\d+|" + "|".join(
            sorted(
                _WORD_NUMBERS,
                key=len,
                reverse=True,
            )
        )
        match = re.search(
            rf"\b({number})\s+days?\s+ago\b",
            text,
        )
        if not match:
            return None

        value = self._number(match.group(1))
        if value is None or value < 0 or value > 3650:
            return None

        return self._single(
            today - timedelta(days=value),
            "relative_day",
        )

    @staticmethod
    def _number(value: str) -> int | None:
        if value.isdigit():
            return int(value)
        return _WORD_NUMBERS.get(value)

    @staticmethod
    def _safe_date(
        year: int,
        month: int,
        day: int,
    ) -> date | None:
        try:
            return date(year, month, day)
        except ValueError:
            return None

    @staticmethod
    def _single(
        value: date,
        source: str,
    ) -> TemporalScope:
        rendered = value.isoformat()
        return TemporalScope(
            start_day=rendered,
            end_day=rendered,
            explicit=True,
            source=source,
        )

    @staticmethod
    def _range(
        start: date,
        end: date,
        source: str,
    ) -> TemporalScope:
        return TemporalScope(
            start_day=start.isoformat(),
            end_day=end.isoformat(),
            explicit=True,
            source=source,
        )

    @staticmethod
    def _full_history() -> TemporalScope:
        return TemporalScope(
            start_day=None,
            end_day=None,
            explicit=False,
            source=None,
        )


@dataclass(frozen=True, slots=True)
class QueryPlan:
    temporal: TemporalScope
    content_type: str | None
    app: str | None
    entities: tuple[tuple[str, str], ...]


_APP_ALIASES: tuple[
    tuple[str, str, str],
    ...
] = (
    ("microsoft outlook", "Microsoft Outlook", "email"),
    ("outlook", "Microsoft Outlook", "email"),
    ("google chrome", "Google Chrome", "browsing"),
    ("chrome", "Google Chrome", "browsing"),
    ("microsoft edge", "Microsoft Edge", "browsing"),
    ("edge", "Microsoft Edge", "browsing"),
    ("visual studio code", "Visual Studio Code", "code"),
    ("vs code", "Visual Studio Code", "code"),
    ("vscode", "Visual Studio Code", "code"),
    ("microsoft word", "Microsoft Word", "document"),
    ("safari", "Safari", "browsing"),
    ("firefox", "Firefox", "browsing"),
    ("messages", "Messages", "chat"),
    ("whatsapp", "WhatsApp", "chat"),
    ("signal", "Signal", "chat"),
    ("telegram", "Telegram", "chat"),
    ("slack", "Slack", "chat"),
    ("discord", "Discord", "chat"),
    ("teams", "Microsoft Teams", "chat"),
    ("mail", "Mail", "email"),
    ("thunderbird", "Thunderbird", "email"),
    ("xcode", "Xcode", "code"),
    ("pycharm", "PyCharm", "code"),
    ("cursor", "Cursor", "code"),
    ("terminal", "Terminal", "terminal"),
    ("iterm2", "iTerm2", "terminal"),
    ("iterm", "iTerm2", "terminal"),
    ("powershell", "PowerShell", "terminal"),
    ("pages", "Pages", "document"),
    ("preview", "Preview", "document"),
    ("textedit", "TextEdit", "document"),
)

_CONTENT_PATTERNS: tuple[
    tuple[str, tuple[str, ...]],
    ...
] = (
    (
        "browsing",
        (
            "browsing",
            "browse",
            "browser",
            "website",
            "web page",
            "article",
            "search results",
        ),
    ),
    (
        "email",
        (
            "email",
            "mail",
            "inbox",
        ),
    ),
    (
        "chat",
        (
            "talk with",
            "talked with",
            "chat with",
            "chatted with",
            "message",
            "conversation",
            "discuss",
        ),
    ),
    (
        "code",
        (
            "code",
            "coding",
            "source file",
            "repository",
            "editing",
        ),
    ),
    (
        "terminal",
        (
            "terminal",
            "command",
            "shell",
            "console",
        ),
    ),
    (
        "document",
        (
            "document",
            "pdf",
            "spreadsheet",
            "presentation",
        ),
    ),
)

_REJECTED_PERSON_TERMS = {
    "anyone",
    "everybody",
    "everyone",
    "nobody",
    "person",
    "somebody",
    "someone",
    "today",
    "tomorrow",
    "yesterday",
}


class QueryPlanner:
    """Build a deterministic metadata-first retrieval plan."""

    def __init__(self) -> None:
        self._temporal = TemporalPlanner()

    def plan(
        self,
        query: str,
        *,
        now: datetime | None = None,
    ) -> QueryPlan:
        original = " ".join(
            str(query or "").split()
        )
        folded = original.casefold()

        temporal = self._temporal.parse(
            original,
            now=now,
        )
        app, app_content_type = self._app(folded)
        content_type = (
            app_content_type
            or self._content_type(folded)
        )
        entities = self._entities(
            original,
            folded,
        )

        # Explicit person-conversation language is a chat constraint even when
        # no particular messaging application was named.
        if entities and content_type is None:
            content_type = "chat"

        return QueryPlan(
            temporal=temporal,
            content_type=content_type,
            app=app,
            entities=entities,
        )

    @staticmethod
    def _app(
        folded: str,
    ) -> tuple[str | None, str | None]:
        for alias, canonical, content_type in _APP_ALIASES:
            if re.search(
                rf"\b{re.escape(alias)}\b",
                folded,
            ):
                return canonical, content_type
        return None, None

    @staticmethod
    def _content_type(
        folded: str,
    ) -> str | None:
        for content_type, phrases in _CONTENT_PATTERNS:
            if any(
                re.search(
                    rf"\b{re.escape(phrase)}\b",
                    folded,
                )
                for phrase in phrases
            ):
                return content_type
        return None

    def _entities(
        self,
        original: str,
        folded: str,
    ) -> tuple[tuple[str, str], ...]:
        candidates: list[str] = []

        patterns = (
            r"\b(?:talk|talked|chat|chatted|spoke|message|messaged)"
            r"\s+(?:to|with)\s+([A-Z][\w'’-]*(?:\s+[A-Z][\w'’-]*){0,3})",
            r"\b([A-Z][\w'’-]*(?:\s+[A-Z][\w'’-]*){0,3})"
            r"\s+and\s+I\s+(?:discuss|discussed|talk|talked|chat|chatted)",
        )

        for pattern in patterns:
            match = re.search(pattern, original)
            if match:
                candidates.append(
                    match.group(1).strip(" .,?!:;")
                )

        unique: list[tuple[str, str]] = []
        seen: set[str] = set()

        for candidate in candidates:
            normalised = " ".join(
                candidate.casefold().split()
            )
            if (
                not normalised
                or normalised in _REJECTED_PERSON_TERMS
                or normalised in seen
            ):
                continue
            seen.add(normalised)
            unique.append(("person", candidate))

        return tuple(unique)
