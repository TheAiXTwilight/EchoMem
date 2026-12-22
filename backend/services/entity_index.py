"""Privacy-safe exact entity indexing.

This service does not extract entities. It only indexes explicitly supplied
entities after verifying that their referenced memory passed the persistent
privacy decision.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..storage.crypto import Vault, normalize_search_value, vault
from ..storage.db import Database, db


@dataclass(frozen=True, slots=True)
class EntityMatch:
    """Decrypted internal retrieval result.

    The blind token and database entity-row identifier are deliberately not
    included. Memory references are for internal retrieval routing and must
    not be spoken or returned in assistant-facing answers.
    """

    entity_type: str
    value: str
    confidence: float
    created_at: float
    memory_id: str | None
    episode_id: str | None


class EntityIndex:
    """Create and query encrypted exact-match entity indexes."""

    def __init__(
        self,
        *,
        database: Database = db,
        vault: Vault = vault,
    ) -> None:
        self._database = database
        self._vault = vault

    def index_memory_entity(
        self,
        *,
        memory_id: str,
        entity_type: str,
        value: str,
        confidence: float,
        created_at: float | None = None,
    ) -> int:
        """Index one entity only for a retained privacy-approved memory."""
        record = self._database.get_memory(memory_id)

        if record is None:
            raise ValueError("referenced memory does not exist")

        if bool(record.get("dropped")) or bool(record.get("sensitive")):
            raise ValueError(
                "referenced memory is not privacy-approved"
            )

        normalised_type = self._validate_entity_type(entity_type)
        confidence_value = self._validate_confidence(confidence)

        # Derive and encrypt before opening the database write transaction.
        # Both operations fail closed while the vault is locked.
        blind_token = self._vault.blind_token(
            normalised_type,
            value,
        )
        value_blob = self._vault.encrypt_entity_value(
            value,
            entity_type=normalised_type,
        )

        return self._database.add_entity(
            entity_type=normalised_type,
            blind_token=blind_token,
            value_blob=value_blob,
            confidence=confidence_value,
            memory_id=memory_id,
            created_at=created_at,
        )

    def find(
        self,
        *,
        entity_type: str,
        value: str,
        limit: int = 100,
    ) -> list[EntityMatch]:
        """Find exact entity matches and decrypt only their display values."""
        normalised_type = self._validate_entity_type(entity_type)

        if limit < 1:
            raise ValueError("limit must be at least 1")

        blind_token = self._vault.blind_token(
            normalised_type,
            value,
        )
        rows = self._database.find_entities(
            entity_type=normalised_type,
            blind_token=blind_token,
            limit=min(int(limit), 1000),
        )

        matches: list[EntityMatch] = []
        for row in rows:
            value_blob = row.get("value_blob")
            if not value_blob:
                continue

            matches.append(
                EntityMatch(
                    entity_type=normalised_type,
                    value=self._vault.decrypt_entity_value(
                        str(value_blob),
                        entity_type=normalised_type,
                    ),
                    confidence=float(row["confidence"]),
                    created_at=float(row["created_at"]),
                    memory_id=self._optional_text(
                        row.get("memory_id")
                    ),
                    episode_id=self._optional_text(
                        row.get("episode_id")
                    ),
                )
            )

        return matches

    @staticmethod
    def _validate_entity_type(entity_type: str) -> str:
        normalised = normalize_search_value(entity_type)
        if not normalised:
            raise ValueError("entity_type must not be empty")
        return normalised

    @staticmethod
    def _validate_confidence(confidence: float) -> float:
        value = float(confidence)
        if not 0.0 <= value <= 1.0:
            raise ValueError(
                "confidence must be between 0.0 and 1.0"
            )
        return value

    @staticmethod
    def _optional_text(value: Any) -> str | None:
        return str(value) if value is not None else None


entity_index = EntityIndex()
