"""Embedding engine — nomic-embed-text:v1.5 through Ollama.

768-dimensional, 8192-token native context, 274 MB. Ollama's default
``num_ctx`` of 2048 silently truncates long captions, so we always pass an
explicit context size (see ``ECHOMEM_EMBED_NUM_CTX``).
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
from typing import Any, Sequence

from ..core.config import settings
from .base import EngineUnavailable, Timer
from .ollama import ollama

logger = logging.getLogger("echomem.embed")


class Embedder:
    """Primary embedder: nomic-embed-text via local Ollama."""

    name = "nomic-embed-text"

    def __init__(self, client: Any = None, model: str | None = None, dim: int | None = None) -> None:
        self.client = client or ollama
        self.model = model or settings.embed_model
        self.dim = int(dim or settings.embed_dim)

    async def available(self) -> tuple[bool, str]:
        ok, detail = await self.client.ping()
        if not ok:
            return False, f"ollama daemon unreachable ({detail})"
        try:
            if not await self.client.has_model(self.model):
                return False, f"model {self.model!r} not pulled yet"
        except Exception as exc:
            return False, str(exc)
        return True, f"ollama model={self.model} dim={self.dim}"

    def describe(self) -> dict[str, Any]:
        return {
            "engine": self.name,
            "model": self.model,
            "dim": self.dim,
            "backend": "ollama",
            "num_ctx": settings.embed_num_ctx,
            "keep_alive": settings.embed_keep_alive,
        }

    async def embed_one(self, text: str) -> list[float]:
        vectors = await self.embed_many([text])
        return vectors[0]

    async def embed_many(self, texts: Sequence[str]) -> list[list[float]]:
        cleaned = [_prepare(text) for text in texts]
        with Timer() as timer:
            vectors = await self.client.embed(self.model, cleaned)
        if not vectors or len(vectors) != len(cleaned):
            raise EngineUnavailable(self.name, "ollama returned no embeddings")
        if len(vectors[0]) != self.dim:
            logger.warning(
                "embedding dim %s != configured %s; update ECHOMEM_EMBED_DIM",
                len(vectors[0]),
                self.dim,
            )
        logger.debug("embedded %d texts in %dms", len(cleaned), timer.ms)
        return [list(map(float, vec)) for vec in vectors]


class HashingEmbedder:
    """Deterministic local fallback embedder (offline demo mode only).

    This is NOT a neural embedding model — it is a signed feature-hashing
    (a.k.a. "hashing trick") projector over word uni/bi-grams, L2-normalised.
    It captures lexical overlap well enough to exercise the full
    embed → LanceDB → retrieve path on a machine with no model weights.
    Every response produced while it is active is tagged ``engine="fallback"``.
    """

    name = "hashing-fallback"
    _TOKEN = re.compile(r"[a-z0-9']+")

    def __init__(self, dim: int | None = None) -> None:
        self.dim = int(dim or settings.embed_dim)

    async def available(self) -> tuple[bool, str]:
        return True, "always available (deterministic hashing projector, no model required)"

    def describe(self) -> dict[str, Any]:
        return {
            "engine": self.name,
            "model": "signed-hashing-trick(uni+bigrams)",
            "dim": self.dim,
            "backend": "local",
            "note": "fallback only — enable ECHOMEM_OFFLINE_DEMO_MODE to allow it",
        }

    def _features(self, text: str) -> list[tuple[str, float]]:
        tokens = self._TOKEN.findall(text.lower())
        features: list[tuple[str, float]] = []
        for token in tokens:
            features.append((token, 1.0))
        for first, second in zip(tokens, tokens[1:]):
            features.append((f"{first}_{second}", 0.7))
        return features

    def embed_sync(self, text: str) -> list[float]:
        vector = [0.0] * self.dim
        for feature, weight in self._features(text):
            digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
            index = int.from_bytes(digest[:4], "big") % self.dim
            sign = 1.0 if digest[4] & 1 else -1.0
            vector[index] += sign * weight
        norm = math.sqrt(sum(value * value for value in vector)) or 1.0
        return [value / norm for value in vector]

    async def embed_one(self, text: str) -> list[float]:
        return self.embed_sync(text)

    async def embed_many(self, texts: Sequence[str]) -> list[list[float]]:
        return [self.embed_sync(text) for text in texts]


def _prepare(text: str) -> str:
    return (text or "").strip().replace("\n", " ")[:6000]


embedder = Embedder()
hash_embedder = HashingEmbedder()


