"""Semantic retrieval over EchoMem memory.

Pipeline: embed the query with nomic-embed-text → LanceDB nearest-neighbour
search → hydrate metadata from SQLite → fuse vector distance with a recency
prior → return ranked hits.

The recency prior matters for this product: "when did I last work on X" is a
question about the *latest* match, and a pure vector ranking will happily
return a better-matching moment from three weeks ago.
"""

from __future__ import annotations

import logging
import math
import re
import time
from difflib import SequenceMatcher
from datetime import datetime
from typing import Any, Sequence

from ..core.config import settings
from ..models.registry import registry
from ..storage.db import db
from ..storage.crypto import VaultLockedError, vault
from ..storage.vector import store

logger = logging.getLogger("echomem.retrieval")


def _hydrate(row: dict[str, Any], distance: float | None) -> dict[str, Any]:
    memory_id = str(row.get("id"))
    record = db.get_memory(memory_id) or {}
    ts = float(record.get("ts") or row.get("ts") or 0.0)
    caption = record.get("caption") or ""
    if record.get("text_blob"):
        try:
            caption = vault.decrypt_text(record["text_blob"])
        except (VaultLockedError, ValueError):
            caption = "[encrypted — unlock the vault to read this memory]"

    title = ""
    if record.get("title_blob"):
        try:
            title = vault.decrypt_text(record["title_blob"])
        except (VaultLockedError, ValueError):
            title = "[encrypted — unlock the vault to read this title]"
    elif record.get("title"):
        # Temporary compatibility for records pending the controlled backfill.
        title = str(record["title"])
    similarity = 1.0 / (1.0 + float(distance or 0.0))
    age_days = max(0.0, (time.time() - ts) / 86400.0) if ts else 0.0
    recency = math.exp(-age_days / max(0.5, float(settings.retrieval_time_decay_days)))
    score = 0.78 * similarity + 0.22 * recency
    return {
        "id": memory_id,
        "score": round(score, 5),
        "similarity": round(similarity, 5),
        "distance": round(float(distance or 0.0), 6),
        "recency": round(recency, 5),
        "ts": ts,
        "time_human": _human(ts),
        "day": record.get("day") or row.get("day") or "",
        "app": record.get("app") or row.get("app") or "",
        "title": title,
        "caption": caption,
        "frame_path": record.get("frame_path") or "",
        "sensitive": bool(record.get("sensitive")),
        "engine": record.get("engine") or "",
    }


def _human(ts: float) -> str:
    if not ts:
        return "unknown time"
    moment = datetime.fromtimestamp(ts)
    delta = datetime.now() - moment
    minutes = delta.total_seconds() / 60.0
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{int(minutes)} min ago"
    if minutes < 60 * 24:
        return f"{int(minutes // 60)} h ago"
    if delta.days < 7:
        return f"{delta.days} d ago"
    return moment.strftime("%d %b %Y, %H:%M")


_CONTENT_REQUEST_PATTERN = re.compile(
    r"\b(?:content|contents|contain|contains|contained|"
    r"say|says|said|read|quote|summarize|summarise|"
    r"explain|document|file|text file|message|email|note)\b",
    flags=re.IGNORECASE,
)

_TITLE_STOP_WORDS = {
    "a",
    "an",
    "and",
    "content",
    "contents",
    "document",
    "file",
    "in",
    "of",
    "on",
    "please",
    "say",
    "says",
    "said",
    "tell",
    "text",
    "the",
    "to",
    "what",
    "was",
}


def _normalise_spoken_digits(value: str) -> str:
    """Collapse spoken-style digit sequences such as 7-3-1-9 to 7319."""
    text = str(value or "").casefold()

    pattern = re.compile(
        r"(?<!\d)(\d(?:[\s-]+\d){2,})(?!\d)"
    )

    return pattern.sub(
        lambda match: re.sub(
            r"\D",
            "",
            match.group(1),
        ),
        text,
    )


def _title_tokens(value: str) -> set[str]:
    normalised = _normalise_spoken_digits(value)

    tokens = {
        token
        for token in re.findall(
            r"[a-z0-9]+",
            normalised,
        )
        if token not in _TITLE_STOP_WORDS
        and token not in {
            "txt",
            "pdf",
            "doc",
            "docx",
            "rtf",
        }
    }

    return tokens


def _is_content_request(query: str) -> bool:
    return bool(
        _CONTENT_REQUEST_PATTERN.search(
            str(query or "")
        )
    )


def _title_match_strength(
    query: str,
    title: str,
) -> int:
    """Return conservative title strength for an explicit content request.

    Exact meaningful tokens remain authoritative. A long numeric token is a
    strong speech-safe anchor because 7319 may be transcribed as 7-3-1-9.
    The final fuzzy check handles observed proper-name phonetic errors, but
    requires a close multi-word phrase and never examines caption text.
    """
    query_normalised = _normalise_spoken_digits(
        query
    )
    title_normalised = _normalise_spoken_digits(
        title
    )

    query_tokens = _title_tokens(
        query_normalised
    )
    title_tokens = _title_tokens(
        title_normalised
    )

    if not query_tokens or not title_tokens:
        return 0

    overlap = query_tokens & title_tokens
    numeric_overlap = {
        token
        for token in overlap
        if token.isdigit()
        and len(token) >= 3
    }

    if numeric_overlap:
        return 4

    if len(overlap) >= 3:
        return 4

    if len(overlap) >= 2:
        return 3

    title_words = [
        token
        for token in re.findall(
            r"[a-z]+",
            title_normalised,
        )
        if token not in _TITLE_STOP_WORDS
        and token not in {
            "txt",
            "pdf",
            "doc",
            "docx",
            "rtf",
        }
    ]

    query_words = re.findall(
        r"[a-z]+",
        query_normalised,
    )

    # Fuzzy matching is intentionally limited to a two-to-four-word visible
    # title phrase. Single-word similarities are too ambiguous to rerank.
    if len(title_words) < 2:
        return 0

    maximum_window = min(
        4,
        len(title_words) + 1,
    )
    target = " ".join(title_words)

    best_ratio = 0.0

    for size in range(
        max(2, len(title_words) - 1),
        maximum_window + 1,
    ):
        for index in range(
            0,
            len(query_words) - size + 1,
        ):
            candidate = " ".join(
                query_words[
                    index:index + size
                ]
            )
            ratio = SequenceMatcher(
                None,
                candidate,
                target,
            ).ratio()
            best_ratio = max(
                best_ratio,
                ratio,
            )

    return 2 if best_ratio >= 0.72 else 0


def _rerank_content_title_hits(
    query: str,
    hits: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Prefer useful genuine-title evidence for explicit content requests."""
    if not _is_content_request(query):
        return list(hits)

    decorated: list[
        tuple[int, int, float, int, dict[str, Any]]
    ] = []

    for original_index, hit in enumerate(hits):
        strength = _title_match_strength(
            query,
            str(hit.get("title") or ""),
        )
        caption_words = len(
            str(hit.get("caption") or "").split()
        )
        substantial = int(
            strength > 0
            and caption_words >= 12
        )
        score = float(hit.get("score") or 0.0)

        decorated.append(
            (
                strength,
                substantial,
                score,
                -original_index,
                hit,
            )
        )

    decorated.sort(
        key=lambda item: item[:4],
        reverse=True,
    )

    return [
        item[4]
        for item in decorated
    ]


class Retriever:
    """Embed → search → fuse → hydrate."""

    async def search(
        self,
        query: str,
        top_k: int | None = None,
        app: str | None = None,
        day: str | None = None,
    ) -> dict[str, Any]:
        query = (query or "").strip()
        if not query:
            return {"query": query, "hits": [], "engine": None, "mode": registry.mode("embed")}

        started = time.perf_counter()
        vector, mode = await registry.embed_one(query)
        requested_limit = int(
            top_k or settings.retrieval_top_k
        )
        candidate_limit = (
            max(requested_limit, 12)
            if _is_content_request(query)
            else requested_limit
        )

        where = None
        if app:
            where = f"app LIKE '%{_escape(app)}%'"

        rows = store.search(
            vector,
            limit=candidate_limit,
            where=where,
        )

        hits = [
            _hydrate(
                row,
                row.get("_distance"),
            )
            for row in rows
        ]

        if day:
            hits = [
                hit
                for hit in hits
                if hit.get("day") == day
            ]

        hits.sort(
            key=lambda hit: hit["score"],
            reverse=True,
        )
        hits = [
            hit
            for hit in hits
            if hit["score"]
            >= settings.retrieval_min_score
        ]
        hits = _rerank_content_title_hits(
            query,
            hits,
        )
        hits = hits[:requested_limit]

        return {
            "query": query,
            "hits": hits,
            "engine": registry.get("embed").name if registry.get("embed") else None,
            "mode": mode,
            "top_k": requested_limit,
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "index_size": store.count(),
        }

    async def similar(self, memory_id: str, top_k: int = 5) -> dict[str, Any]:
        record = db.get_memory(memory_id)
        if not record:
            return {"query": memory_id, "hits": [], "engine": None, "mode": registry.mode("embed")}
        return await self.search(record.get("caption") or "", top_k=top_k)

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = db.list_memories(limit=limit)
        return [_hydrate({"id": row["id"], "ts": row["ts"]}, None) for row in rows]


def _escape(value: str) -> str:
    return value.replace("'", "''")


retriever = Retriever()


