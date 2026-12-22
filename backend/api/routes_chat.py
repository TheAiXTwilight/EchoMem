"""Chat / question answering endpoints (JSON + SSE streaming)."""

from __future__ import annotations

import json
import logging
import time

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from ..models.registry import registry
from ..retrieval.daily_summary_answers import deterministic_summary_answer
from ..retrieval.daily_summary_retriever import daily_summary_retriever
from ..retrieval.episode_answers import deterministic_episode_answer
from ..retrieval.episode_retriever import episode_retriever
from ..retrieval.retriever import retriever
from ..retrieval.semantic_episode import semantic_episode_ranker
from ..services.assistant import _safe_sources, assistant
from .schemas import ChatRequest, ChatResponse, QueryRequest

logger = logging.getLogger("echomem.api.chat")

router = APIRouter(prefix="/api", tags=["chat"])


async def _retrieve_evidence(
    question: str,
    top_k: int,
) -> tuple[dict, list[dict], tuple[str, dict] | None]:
    """Summary overview, then exact episodes, then constrained semantics."""
    stages: dict[str, int] = {
        "summary_retrieval": 0,
        "exact_retrieval": 0,
        "semantic_ranking": 0,
        "context_hydration": 0,
        "vector_fallback": 0,
    }

    summary_started = time.perf_counter()
    summary_result = daily_summary_retriever.search(
        question
    )
    stages["summary_retrieval"] = int(
        (time.perf_counter() - summary_started) * 1000
    )
    summary_answer = deterministic_summary_answer(
        summary_result
    )

    if summary_answer is not None:
        hits = daily_summary_retriever.context_for_hits(
            summary_result.hits
        )
        return (
            {
                "query": question,
                "hits": hits,
                "engine": "daily-summary",
                "mode": "daily_summary",
                "latency_stages_ms": stages,
            },
            hits,
            summary_answer,
        )

    exact_started = time.perf_counter()
    episode_result = episode_retriever.search(
        question,
        limit=max(top_k * 10, 50),
    )
    stages["exact_retrieval"] = int(
        (time.perf_counter() - exact_started) * 1000
    )

    deterministic = deterministic_episode_answer(
        question,
        episode_result,
    )

    if deterministic is not None:
        selected_hits = episode_result.hits[:top_k]
        context_started = time.perf_counter()
        hits = episode_retriever.context_for_hits(
            selected_hits,
            limit=top_k,
        )
        stages["context_hydration"] = int(
            (time.perf_counter() - context_started) * 1000
        )
        return (
            {
                "query": question,
                "hits": hits,
                "engine": "episode-metadata",
                "mode": episode_result.mode,
                "latency_stages_ms": stages,
            },
            hits,
            deterministic,
        )

    if episode_result.hits:
        ranking_started = time.perf_counter()
        ranked = await semantic_episode_ranker.rank(
            question,
            episode_result.hits,
            limit=top_k,
        )
        stages["semantic_ranking"] = int(
            (time.perf_counter() - ranking_started) * 1000
        )

        context_started = time.perf_counter()
        hits = episode_retriever.context_for_hits(
            ranked,
            limit=top_k,
        )
        stages["context_hydration"] = int(
            (time.perf_counter() - context_started) * 1000
        )

        return (
            {
                "query": question,
                "hits": hits,
                "engine": "episode-semantic",
                "mode": "semantic_within_exact_filters",
                "latency_stages_ms": stages,
            },
            hits,
            None,
        )

    vector_started = time.perf_counter()
    result = await retriever.search(
        question,
        top_k=top_k,
    )
    stages["vector_fallback"] = int(
        (time.perf_counter() - vector_started) * 1000
    )
    result["latency_stages_ms"] = stages
    return result, result.get("hits", []), None


async def _grounded_answer(
    question: str,
    top_k: int = 6,
) -> tuple[str, list[dict], dict]:
    """Retrieve grounded evidence and record observed stage latency."""
    started = time.perf_counter()

    try:
        result, hits, deterministic = await _retrieve_evidence(
            question,
            top_k,
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=503,
            detail="Local memory retrieval is unavailable.",
        ) from exc

    synthesis_started = time.perf_counter()

    if deterministic is not None:
        answer, answer_meta = deterministic
        meta = {
            **answer_meta,
            "mode": result.get("mode"),
        }
    else:
        from ..core.profile_manager import profile_manager

        engine = registry.get("vlm")
        if (
            profile_manager.config.answer_mode == "extractive"
            or engine is None
        ):
            answer = _extractive_answer(hits)
            meta = {
                "engine": "extractive",
                "mode": profile_manager.state.value,
            }
        else:
            answer, meta = await engine.answer(
                question,
                context=hits,
            )

    stages = dict(
        result.get("latency_stages_ms") or {}
    )
    stages["answer_synthesis"] = int(
        (time.perf_counter() - synthesis_started) * 1000
    )
    stages["total"] = int(
        (time.perf_counter() - started) * 1000
    )

    meta["latency_ms"] = stages["total"]
    meta["latency_stages_ms"] = stages

    safe_hits = _safe_sources(hits)
    return (
        (answer or "").strip(),
        safe_hits,
        {
            **result,
            **meta,
            "hits": safe_hits,
            "latency_stages_ms": stages,
        },
    )


@router.post("/chat", response_model=ChatResponse)
async def chat(payload: ChatRequest) -> ChatResponse:
    """Answer a question about captured screen memory."""
    answer, hits, meta = await _grounded_answer(payload.message, payload.top_k)
    spoken = False
    if payload.speak:
        spoken = bool((await assistant.say(answer)).get("spoken"))
    return ChatResponse(
        answer=answer,
        question=payload.message,
        sources=hits,
        engine=meta.get("engine"),
        mode=meta.get("mode") or registry.mode("vlm"),
        latency_ms=int(meta.get("latency_ms", 0)),
        spoken=spoken,
    )


@router.post("/query")
async def query(payload: QueryRequest) -> dict:
    """Alias for /api/chat with app/day filters on retrieval."""
    try:
        result = await retriever.search(
            payload.query, top_k=payload.top_k, app=payload.app, day=payload.day
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="Local memory retrieval is unavailable.") from exc
    from ..core.profile_manager import profile_manager
    hits = result.get("hits", [])
    engine = registry.get("vlm")
    if profile_manager.config.answer_mode == "extractive" or engine is None:
        answer = _extractive_answer(hits)
        meta = {"engine": "extractive"}
    else:
        answer, meta = await engine.answer(payload.query, context=hits)
    return {
        "answer": answer.strip(),
        "question": payload.query,
        "sources": _safe_sources(result.get("hits", [])),
        "retrieval": {
            k: v
            for k, v in result.items()
            if k != "hits"
        },
        "engine": meta.get("engine"),
        "mode": registry.mode("vlm"),
    }


@router.post("/chat/stream")
async def chat_stream(payload: ChatRequest) -> StreamingResponse:
    """Server-Sent Events: ``sources`` first, then ``token`` deltas, then ``done``."""

    async def _generate():
        started = time.perf_counter()
        result, hits, deterministic = await _retrieve_evidence(
            payload.message,
            payload.top_k,
        )
        safe_hits = _safe_sources(hits)
        yield _sse(
            "sources",
            {
                "sources": safe_hits,
                "mode": result.get("mode")
                or registry.mode("embed"),
                "index_size": store_count(),
            },
        )

        if deterministic is not None:
            answer, meta = deterministic
            yield _sse("token", {"text": answer})
            yield _sse(
                "done",
                {
                    "answer": answer,
                    "engine": meta.get(
                        "engine",
                        "episode-metadata",
                    ),
                    "mode": result.get("mode"),
                    "latency_ms": int(
                        (time.perf_counter() - started)
                        * 1000
                    ),
                },
            )
            return

        from ..core.profile_manager import profile_manager
        engine = registry.get("vlm")
        if profile_manager.config.answer_mode == "extractive" or engine is None:
            answer = _extractive_answer(hits)
            yield _sse("token", {"text": answer})
            yield _sse("done", {
                "answer": answer, "engine": "extractive",
                "mode": profile_manager.state.value,
                "latency_ms": int((time.perf_counter() - started) * 1000),
            })
            return

        collected: list[str] = []
        generation_metrics: dict[str, int] = {}

        try:
            async for token in engine.answer_stream(
                payload.message,
                context=hits,
                metrics=generation_metrics,
            ):
                collected.append(token)
                yield _sse(
                    "token",
                    {"text": token},
                )
        except Exception as exc:  # pragma: no cover - model dependent
            logger.error(
                "streaming answer failed: %s",
                type(exc).__name__,
            )
            yield _sse(
                "error",
                {
                    "message": (
                        "The local answer engine failed."
                    )
                },
            )
            return

        answer = "".join(collected).strip()
        yield _sse(
            "done",
            {
                "answer": answer,
                "engine": getattr(
                    engine,
                    "name",
                    "unknown",
                ),
                "mode": registry.mode("vlm"),
                "latency_ms": int(
                    (
                        time.perf_counter()
                        - started
                    )
                    * 1000
                ),
                "eval_count": generation_metrics.get(
                    "eval_count"
                ),
                "eval_duration_ns": generation_metrics.get(
                    "eval_duration_ns"
                ),
            },
        )

    return StreamingResponse(_generate(), media_type="text/event-stream")


def _extractive_answer(hits: list[dict]) -> str:
    if not hits:
        return "I could not find that in your saved memories."
    hit = hits[0]
    caption = " ".join(str(hit.get("caption") or "").split())
    app = str(hit.get("app") or "an application")
    when = str(hit.get("time_human") or "")
    prefix = f"In {app}" + (f" {when}" if when else "")
    return f"{prefix}, {caption}" if caption else f"I found a matching memory in {app}."


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


def store_count() -> int:
    from ..storage.vector import store

    return store.count()




