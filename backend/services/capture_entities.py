"""Conservative entity indexing from approved capture metadata."""

from __future__ import annotations

from dataclasses import dataclass

from .entity_index import EntityIndex, entity_index
from .episode_builder import classify_content_type


_REJECTED_TITLES = {
    "",
    "chat",
    "chats",
    "conversation",
    "conversations",
    "messages",
    "new message",
    "search",
    "settings",
    "slack",
    "telegram",
    "whatsapp",
}


@dataclass(frozen=True, slots=True)
class CaptureEntityResult:
    indexed: bool
    entity_type: str | None = None


class CaptureEntityIndexer:
    def __init__(
        self,
        *,
        entities: EntityIndex = entity_index,
    ) -> None:
        self._entities = entities

    def index_approved_memory(
        self,
        *,
        memory_id: str,
        app: str,
        title: str,
        created_at: float,
    ) -> CaptureEntityResult:
        """Index an explicit chat title without claiming it is a person."""
        if classify_content_type(app) != "chat":
            return CaptureEntityResult(indexed=False)

        value = " ".join(str(title or "").split())
        if value.casefold() in _REJECTED_TITLES:
            return CaptureEntityResult(indexed=False)

        # Reject unusually long titles that are more likely message previews or
        # channel descriptions than stable conversation labels.
        if len(value) > 120 or len(value.split()) > 8:
            return CaptureEntityResult(indexed=False)

        self._entities.index_memory_entity(
            memory_id=memory_id,
            entity_type="conversation",
            value=value,
            confidence=0.75,
            created_at=created_at,
        )
        return CaptureEntityResult(
            indexed=True,
            entity_type="conversation",
        )


capture_entity_indexer = CaptureEntityIndexer()
