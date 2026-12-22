"""Minimal async Ollama HTTP client (local inference only — never a cloud API).

Implements the three endpoints EchoMem needs:
  * ``GET  /api/tags``      — list locally installed models
  * ``POST /api/chat``      — chat / vision completion (Qwen3.5)
  * ``POST /api/embed``     — embeddings (nomic-embed-text), with legacy fallback
"""

from __future__ import annotations

import base64
import logging
from pathlib import Path
from typing import Any, AsyncIterator, Sequence

import httpx

from ..core.config import settings
from .base import EngineUnavailable

logger = logging.getLogger("echomem.ollama")


class OllamaClient:
    """Async wrapper around the local Ollama daemon."""

    def __init__(self, host: str | None = None, timeout: float | None = None) -> None:
        self.host = (host or settings.ollama_host).rstrip("/")
        self.timeout = float(timeout or settings.llm_timeout_s)
        self._client: httpx.AsyncClient | None = None

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(base_url=self.host, timeout=self.timeout)
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()

    # ------------------------------------------------------------------ misc
    async def ping(self) -> tuple[bool, str]:
        try:
            resp = await self.client.get("/api/tags")
            if resp.status_code == 200:
                return True, "ok"
            return False, f"HTTP {resp.status_code}"
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}"

    async def tags(self) -> list[dict[str, Any]]:
        resp = await self.client.get("/api/tags")
        resp.raise_for_status()
        return list(resp.json().get("models", []))

    async def has_model(self, name: str) -> bool:
        try:
            tags = await self.tags()
        except Exception:
            return False
        installed = {str(m.get("name", "")) for m in tags} | {
            str(m.get("model", "")) for m in tags
        }
        return name in installed or f"{name}:latest" in installed

    async def running(self) -> list[dict[str, Any]]:
        """Return models currently resident in Ollama memory."""
        try:
            resp = await self.client.get("/api/ps")
            resp.raise_for_status()
            return list(resp.json().get("models", []))
        except Exception:
            return []

    async def unload(self, name: str) -> bool:
        """Ask Ollama to evict a model with a zero keep-alive request."""
        try:
            resp = await self.client.post(
                "/api/generate",
                json={"model": name, "prompt": "", "stream": False, "keep_alive": 0},
            )
            return resp.status_code < 400
        except Exception:
            return False

    async def wait_unloaded(
        self,
        name: str,
        timeout_s: float = 2.0,
        poll_s: float = 0.1,
    ) -> bool:
        """Wait until a model disappears from Ollama residency."""
        import asyncio
        import time

        target = name.removesuffix(":latest")
        deadline = time.monotonic() + max(0.1, timeout_s)

        while time.monotonic() < deadline:
            models = await self.running()
            resident = {
                str(item.get("name") or item.get("model") or "")
                .removesuffix(":latest")
                for item in models
            }
            if target not in resident:
                return True
            await asyncio.sleep(max(0.05, poll_s))

        return False

    async def pull(self, name: str) -> AsyncIterator[dict[str, Any]]:
        """Stream pull progress (used by scripts/pull_models.sh helper)."""
        async with self.client.stream("POST", "/api/pull", json={"name": name}) as resp:
            async for line in resp.aiter_lines():
                if line.strip():
                    import json

                    yield json.loads(line)

    # ------------------------------------------------------------------ chat
    async def chat(
        self,
        model: str,
        messages: list[dict[str, Any]],
        images: Sequence[Path | str] | None = None,
        temperature: float | None = None,
        num_ctx: int | None = None,
        keep_alive: str | None = None,
        format_json: bool = False,
        options_extra: dict[str, Any] | None = None,
    ) -> str:
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
            # Qwen3.5 exposes reasoning separately as message.thinking. EchoMem
            # needs the final answer/JSON in message.content, so disable thinking
            # for predictable output, lower latency, and lower memory use.
            "think": False,
            "options": {
                "temperature": settings.llm_temperature if temperature is None else temperature,
                "num_ctx": int(num_ctx or settings.llm_num_ctx),
            },
            "keep_alive": keep_alive or settings.llm_keep_alive,
        }
        if images:
            payload["images"] = [_b64_image(image) for image in images]
        if format_json:
            payload["format"] = "json"
        if options_extra:
            payload["options"].update(options_extra)
        resp = await self.client.post("/api/chat", json=payload)
        if resp.status_code >= 400:
            raise EngineUnavailable("ollama", f"chat failed HTTP {resp.status_code}: {resp.text[:300]}")
        data = resp.json()
        return (data.get("message") or {}).get("content", "") or ""

    async def chat_stream(
        self,
        model: str,
        messages: list[dict[str, Any]],
        images: Sequence[Path | str] | None = None,
        temperature: float | None = None,
        num_ctx: int | None = None,
        keep_alive: str | None = None,
        metrics: dict[str, int] | None = None,
    ) -> AsyncIterator[str]:
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": True,
            "think": False,
            "options": {
                "temperature": settings.llm_temperature if temperature is None else temperature,
                "num_ctx": int(num_ctx or settings.llm_num_ctx),
            },
            "keep_alive": keep_alive or settings.llm_keep_alive,
        }
        if images:
            payload["images"] = [_b64_image(image) for image in images]
        async with self.client.stream("POST", "/api/chat", json=payload) as resp:
            if resp.status_code >= 400:
                body = await resp.aread()
                raise EngineUnavailable("ollama", f"chat stream HTTP {resp.status_code}: {body[:300]!r}")
            async for line in resp.aiter_lines():
                if not line.strip():
                    continue
                import json

                try:
                    chunk = json.loads(line)
                except ValueError:
                    continue
                token = (
                    chunk.get("message")
                    or {}
                ).get("content", "")

                if token:
                    yield token

                if chunk.get("done"):
                    if metrics is not None:
                        eval_count = chunk.get(
                            "eval_count"
                        )
                        eval_duration = chunk.get(
                            "eval_duration"
                        )

                        if isinstance(
                            eval_count,
                            int,
                        ):
                            metrics[
                                "eval_count"
                            ] = eval_count

                        if isinstance(
                            eval_duration,
                            int,
                        ):
                            metrics[
                                "eval_duration_ns"
                            ] = eval_duration

                    break

    # -------------------------------------------------------------- embeddings
    async def embed(
        self,
        model: str,
        inputs: Sequence[str],
        keep_alive: str | None = None,
        num_ctx: int | None = None,
    ) -> list[list[float]]:
        """Embed one or many texts. Uses /api/embed, falls back to /api/embeddings."""
        if not inputs:
            return []
        try:
            resp = await self.client.post(
                "/api/embed",
                json={
                    "model": model,
                    "input": list(inputs),
                    "keep_alive": keep_alive if keep_alive is not None else settings.embed_keep_alive,
                    "options": {"num_ctx": int(num_ctx or settings.embed_num_ctx)},
                },
            )
            if resp.status_code < 400:
                data = resp.json()
                vectors = data.get("embeddings")
                if vectors:
                    return [[float(x) for x in vec] for vec in vectors]
            else:
                logger.debug("ollama /api/embed HTTP %s, trying legacy endpoint", resp.status_code)
        except Exception as exc:
            logger.debug("ollama /api/embed failed: %s", exc)

        # Legacy single-prompt endpoint (older Ollama builds).
        out: list[list[float]] = []
        for text in inputs:
            resp = await self.client.post(
                "/api/embeddings",
                json={
                    "model": model,
                    "prompt": text,
                    "keep_alive": keep_alive if keep_alive is not None else settings.embed_keep_alive,
                },
            )
            if resp.status_code >= 400:
                raise EngineUnavailable(
                    "ollama",
                    f"embed failed HTTP {resp.status_code}: {resp.text[:200]}",
                    hint=f"ollama pull {model}",
                )
            out.append([float(x) for x in resp.json().get("embedding", [])])
        return out


def _b64_image(image: Path | str) -> str:
    path = Path(image)
    if not path.exists():
        raise FileNotFoundError(f"image not found: {path}")
    return base64.b64encode(path.read_bytes()).decode("ascii")


ollama = OllamaClient()