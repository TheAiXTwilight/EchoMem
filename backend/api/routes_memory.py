"""Memory read/delete endpoints."""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Query

from ..retrieval.retriever import retriever
from ..services.assistant import _safe_sources
from ..services.memory import memory_service
from .schemas import MemorySearchRequest

logger = logging.getLogger("echomem.api.memory")

router = APIRouter(prefix="/api/memory", tags=["memory"])


def _public_memory(record: dict) -> dict:
    """Return readable evidence without storage or identifier metadata."""
    allowed = (
        "ts",
        "day",
        "app",
        "title",
        "caption",
        "encrypted",
        "sensitive",
        "dropped",
        "duration_ms",
    )
    return {
        key: record.get(key)
        for key in allowed
        if key in record
    }


def _public_search_result(result: dict) -> dict:
    public = {
        key: value
        for key, value in result.items()
        if key != "hits"
    }
    public["hits"] = _safe_sources(
        result.get("hits", [])
    )
    return public


def _public_stats(stats: dict) -> dict:
    public = {
        key: value
        for key, value in stats.items()
        if key != "vector_store"
    }

    vector = dict(stats.get("vector_store") or {})
    vector.pop("uri", None)
    public["vector_store"] = vector
    return public


@router.post("/search")
async def search(payload: MemorySearchRequest) -> dict:
    """Semantic search over stored screen memories."""
    engine_check = registry_embed_ready()
    if not engine_check[0]:
        raise HTTPException(status_code=503, detail=engine_check[1])
    result = await retriever.search(
        payload.query,
        top_k=payload.top_k,
    )
    return _public_search_result(result)


@router.get("/search")
async def search_get(q: str = Query(min_length=1), k: int = Query(default=6, ge=1, le=50)) -> dict:
    """GET variant of semantic search."""
    return await search(MemorySearchRequest(query=q, top_k=k))


@router.get("")
async def list_memories(
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    app: str | None = None,
    day: str | None = None,
) -> dict:
    """Most recent memories (newest first)."""
    rows = memory_service.list(limit=limit, offset=offset, app=app, day=day)
    return {
        "memories": [
            _public_memory(row)
            for row in rows
        ],
        "limit": limit,
        "offset": offset,
        "count": len(rows),
    }


@router.get("/stats")
async def stats() -> dict:
    """Counts, per-app breakdown, per-day histogram, vector index size."""
    return _public_stats(
        memory_service.stats()
    )


@router.get("/similar/{memory_id}")
async def similar(memory_id: str, k: int = Query(default=5, ge=1, le=50)) -> dict:
    """Find memories related to a given one."""
    result = await retriever.similar(
        memory_id,
        top_k=k,
    )
    return _public_search_result(result)


@router.get("/{memory_id}")
async def get_memory(memory_id: str) -> dict:
    record = memory_service.get(memory_id)
    if not record:
        raise HTTPException(
            status_code=404,
            detail="memory not found",
        )
    return _public_memory(record)


@router.delete("/{memory_id}")
async def delete_memory(memory_id: str) -> dict:
    removed = memory_service.delete(memory_id)
    if not removed:
        raise HTTPException(
            status_code=404,
            detail="memory not found",
        )
    return {"deleted": True}


@router.delete("")
async def wipe(confirm: bool = Query(default=False)) -> dict:
    """Delete every memory (vector index + metadata). Requires ``?confirm=true``."""
    if not confirm:
        raise HTTPException(status_code=400, detail="pass ?confirm=true to erase all memories")
    return memory_service.wipe()


def registry_embed_ready() -> tuple[bool, str]:
    from ..models.registry import registry

    engine = registry.get("embed")
    if engine is None:
        return False, (
            "Embedding engine unavailable. Start Ollama and run "
            f"'ollama pull {registry.health.get('embed', {}).get('detail', '')}', or set "
            "ECHOMEM_OFFLINE_DEMO_MODE=true."
        )
    return True, "ok"


