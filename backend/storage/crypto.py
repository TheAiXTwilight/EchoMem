"""At-rest encryption vault — PBKDF2-HMAC-SHA256 key derivation + AES-256-GCM.

Design notes
------------
* The master password is never written to disk in any form.
* A random 32-byte salt plus a random 16-byte key-check nonce/verifier pair is
  stored in ``data/db/vault.json``. The verifier is the AES-GCM encryption of a
  fixed constant under the derived key; successful decryption proves the
  password without storing it.
    * Every encrypted blob is a self-describing envelope:
      ``v1.<b64(nonce 12)>.<b64(ciphertext+tag)>`` (three dot-separated parts:
      version, nonce, ciphertext+tag).
* The derived key lives only in process memory (never in the envelope) and is
  wiped on ``lock()``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import unicodedata
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from ..core.config import settings

logger = logging.getLogger("echomem.vault")

KEY_BYTES = 32
NONCE_BYTES = 12
SALT_BYTES = 32
_VERIFIER_PLAINTEXT = b"echomem-vault-v1"
_SEARCH_KEY_INFO = b"echomem-blind-index-v1"
_ENTITY_AAD_PREFIX = b"echomem-entity-v1:"

__all__ = [
    "Vault",
    "vault",
    "VaultLockedError",
    "VaultUninitialisedError",
    "WrongPasswordError",
    "normalize_search_value",
]


class VaultError(Exception):
    """Base class for vault failures."""


class VaultLockedError(VaultError):
    """Raised when an operation requires an unlocked vault."""


class VaultUninitialisedError(VaultError):
    """Raised when no master password has been set yet."""


class WrongPasswordError(VaultError):
    """Raised when the supplied master password does not match the verifier."""


class Vault:
    """Master-password vault with AES-256-GCM payload encryption."""

    def __init__(self, path: Path | None = None, iterations: int | None = None) -> None:
        self._path = Path(path) if path else settings.db_dir / "vault.json"
        self._iterations = int(iterations or settings.pbkdf2_iterations)
        self._key: bytes | None = None
        self._salt: bytes | None = None
        self._search_key: bytes | None = None
        self._lock = threading.RLock()

    # ------------------------------------------------------------- lifecycle
    @property
    def path(self) -> Path:
        return self._path

    @property
    def is_initialised(self) -> bool:
        return self._path.exists() and self._path.stat().st_size > 0

    @property
    def is_unlocked(self) -> bool:
        return self._key is not None

    def status(self) -> dict[str, Any]:
        return {
            "initialised": self.is_initialised,
            "unlocked": self.is_unlocked,
            "iterations": self._iterations,
            "cipher": "AES-256-GCM",
            "kdf": "PBKDF2-HMAC-SHA256",
            "required": settings.vault_required,
            "path": str(self._path),
        }

    def _load_meta(self) -> dict[str, Any]:
        if not self.is_initialised:
            raise VaultUninitialisedError("no master password has been set")
        return json.loads(self._path.read_text(encoding="utf-8"))

    def _derive(self, password: str, salt: bytes) -> bytes:
        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=KEY_BYTES,
            salt=salt,
            iterations=self._iterations,
        )
        return kdf.derive(password.encode("utf-8"))

    def initialise(self, password: str) -> None:
        """Create the vault (first run) with a fresh salt + verifier."""
        if len(password) < 8:
            raise ValueError("master password must be at least 8 characters")
        salt = secrets.token_bytes(SALT_BYTES)
        key = self._derive(password, salt)
        nonce = secrets.token_bytes(NONCE_BYTES)
        verifier = AESGCM(key).encrypt(nonce, _VERIFIER_PLAINTEXT, None)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "kdf": "PBKDF2-HMAC-SHA256",
                    "iterations": self._iterations,
                    "cipher": "AES-256-GCM",
                    "salt": base64.b64encode(salt).decode("ascii"),
                    "verifier_nonce": base64.b64encode(nonce).decode("ascii"),
                    "verifier": base64.b64encode(verifier).decode("ascii"),
                    "created_at": _now(),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        with self._lock:
            self._key, self._salt = key, salt
            self._search_key = None
        logger.info("vault initialised", extra={"echomem": {"path": str(self._path)}})

    def unlock(self, password: str) -> None:
        """Derive the key and verify it against the stored verifier."""
        meta = self._load_meta()
        salt = base64.b64decode(meta["salt"])
        iterations = int(meta.get("iterations", self._iterations))
        kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=KEY_BYTES, salt=salt, iterations=iterations)
        key = kdf.derive(password.encode("utf-8"))
        nonce = base64.b64decode(meta["verifier_nonce"])
        verifier = base64.b64decode(meta["verifier"])
        try:
            AESGCM(key).decrypt(nonce, verifier, None)
        except InvalidTag as exc:  # pragma: no cover - depends on user input
            raise WrongPasswordError("master password does not match the stored verifier") from exc
        with self._lock:
            self._key, self._salt, self._iterations = key, salt, iterations
            self._search_key = None
        logger.info("vault unlocked")

    def lock(self) -> None:
        """Drop the derived key from memory."""
        with self._lock:
            if self._key is not None:
                self._key = b"\x00" * len(self._key)
            if self._search_key is not None:
                self._search_key = b"\x00" * len(self._search_key)
            self._key = None
            self._salt = None
            self._search_key = None
        logger.info("vault locked")

    def change_password(self, old_password: str, new_password: str) -> None:
        """Reject rotation until every encrypted artifact can be re-keyed.

        Password rotation must transactionally re-encrypt text, frames,
        episode metadata, summaries, and entity values, then rebuild blind
        indexes. Changing only the verifier would make retained data
        undecryptable.
        """
        del old_password, new_password
        raise NotImplementedError(
            "password rotation requires transactional data re-encryption "
            "and blind-index rebuilding"
        )

    def _require_key(self) -> bytes:
        with self._lock:
            if self._key is None:
                raise VaultLockedError("vault is locked; POST /api/unlock first")
            return self._key

    def _require_search_key(self) -> bytes:
        """Return a purpose-separated key for blind search tokens."""
        with self._lock:
            if self._key is None or self._salt is None:
                raise VaultLockedError(
                    "vault is locked; POST /api/unlock first"
                )
            if self._search_key is None:
                self._search_key = HKDF(
                    algorithm=hashes.SHA256(),
                    length=KEY_BYTES,
                    salt=self._salt,
                    info=_SEARCH_KEY_INFO,
                ).derive(self._key)
            return self._search_key

    def blind_token(
        self,
        entity_type: str,
        value: str,
    ) -> str:
        """Create a deterministic opaque token for an exact entity match."""
        normalised_type = normalize_search_value(entity_type)
        normalised_value = normalize_search_value(value)

        if not normalised_type:
            raise ValueError("entity_type must not be empty")
        if not normalised_value:
            raise ValueError("search value must not be empty")

        payload = (
            normalised_type.encode("utf-8")
            + b"\x00"
            + normalised_value.encode("utf-8")
        )
        return hmac.new(
            self._require_search_key(),
            payload,
            hashlib.sha256,
        ).hexdigest()

    def encrypt_entity_value(
        self,
        value: str,
        *,
        entity_type: str,
    ) -> str:
        """Encrypt a display value with entity-type domain separation."""
        normalised_type = normalize_search_value(entity_type)
        if not normalised_type:
            raise ValueError("entity_type must not be empty")
        if not value.strip():
            raise ValueError("entity value must not be empty")

        aad = (
            _ENTITY_AAD_PREFIX
            + normalised_type.encode("utf-8")
        )
        return self.encrypt(
            value.encode("utf-8"),
            aad=aad,
        ).decode("ascii")

    def decrypt_entity_value(
        self,
        blob: str,
        *,
        entity_type: str,
    ) -> str:
        """Decrypt a typed entity display value."""
        normalised_type = normalize_search_value(entity_type)
        if not normalised_type:
            raise ValueError("entity_type must not be empty")

        aad = (
            _ENTITY_AAD_PREFIX
            + normalised_type.encode("utf-8")
        )
        return self.decrypt(
            blob.encode("ascii"),
            aad=aad,
        ).decode("utf-8")

    # ----------------------------------------------------------- primitives
    def encrypt(self, plaintext: bytes, aad: bytes | None = None) -> bytes:
        """Encrypt bytes, returning a portable ASCII envelope."""
        key = self._require_key()
        nonce = os.urandom(NONCE_BYTES)
        ciphertext = AESGCM(key).encrypt(nonce, plaintext, aad)
        return b"v1." + base64.b64encode(nonce) + b"." + base64.b64encode(ciphertext)

    def decrypt(self, envelope: bytes, aad: bytes | None = None) -> bytes:
        key = self._require_key()
        parts = envelope.split(b".")
        if len(parts) != 3:
            raise ValueError(
                f"malformed ciphertext envelope: expected 3 parts, got {len(parts)}"
            )
        prefix, nonce_b64, ct_b64 = parts
        if prefix != b"v1":
            raise ValueError(f"unsupported envelope version: {prefix!r}")
        return AESGCM(key).decrypt(base64.b64decode(nonce_b64), base64.b64decode(ct_b64), aad)

    # ---------------------------------------------------------- convenience
    def encrypt_text(self, text: str) -> str:
        return self.encrypt(text.encode("utf-8")).decode("ascii")

    def decrypt_text(self, blob: str) -> str:
        return self.decrypt(blob.encode("ascii")).decode("utf-8")

    def encrypt_file(self, src: Path, dst: Path | None = None) -> Path:
        dst = dst or src.with_suffix(src.suffix + ".enc")
        dst.write_bytes(self.encrypt(src.read_bytes()))
        return dst

    def decrypt_file(self, src: Path, dst: Path | None = None) -> Path:
        target = dst or (src.with_suffix("") if src.suffix == ".enc" else src.with_suffix(".dec"))
        target.write_bytes(self.decrypt(src.read_bytes()))
        return target


def normalize_search_value(value: str) -> str:
    """Normalize an exact-search value without exposing it."""
    text = unicodedata.normalize("NFKC", str(value or ""))
    return " ".join(text.casefold().split())


def _now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


vault = Vault()


