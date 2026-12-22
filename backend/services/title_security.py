"""Encryption and sanitization for legacy memory titles."""

from __future__ import annotations

from typing import Any

from ..storage.crypto import Vault, vault
from ..storage.db import Database, db


class TitleSecurity:
    def __init__(
        self,
        *,
        database: Database = db,
        vault: Vault = vault,
    ) -> None:
        self._database = database
        self._vault = vault

    def protect_pending(self, *, batch_size: int = 100) -> dict[str, int]:
        """Encrypt retained titles and remove unsafe audit-row titles."""
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1")

        encrypted = 0
        cleared = 0

        while True:
            rows = self._database.list_titles_for_backfill(
                limit=batch_size
            )
            if not rows:
                break

            for row in rows:
                memory_id = str(row["id"])
                title = str(row.get("title") or "")

                if bool(row.get("dropped")) or bool(
                    row.get("sensitive")
                ):
                    self._database.clear_unsafe_title(memory_id)
                    cleared += 1
                    continue

                # Encryption occurs before the plaintext-clearing transaction.
                # A locked vault leaves the original title unchanged.
                title_blob = self._vault.encrypt_text(title)
                self._database.store_encrypted_title(
                    memory_id=memory_id,
                    title_blob=title_blob,
                )
                encrypted += 1

        return {
            "encrypted": encrypted,
            "cleared": cleared,
        }

    def decrypt_title(self, record: dict[str, Any]) -> str:
        blob = record.get("title_blob")
        if blob:
            return self._vault.decrypt_text(str(blob))
        return str(record.get("title") or "")


title_security = TitleSecurity()
