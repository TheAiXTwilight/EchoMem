"""The assistant state machine — the thing the overlay actually renders.

State graph (phases are exactly the six values the frontend understands):

    sleeping ──wake──► listening ──utterance──► thinking ──answer──► speaking
        ▲                                                                │
        └────────────── idle ──(idle_return_to_sleep_s)──► ui hide ──────┘

Publishing happens through :mod:`backend.core.events`, so every connected
``/listen`` WebSocket — and any future UI — sees the same timeline.

Two entry points wake the assistant:
  * the wake-word model hearing "Hey Echo" on the microphone, or
  * a programmatic trigger (``POST /api/assistant/wake``, or a WebSocket
    ``{"type":"text_query"}`` message) which is how the loop is exercised on
    machines with no microphone.
"""

from __future__ import annotations

import asyncio
import logging
import re
import tempfile
import time
from pathlib import Path
from typing import Any

from ..audio.barge_in import barge_in
from ..audio.barge_in_observer import BargeInObserver
from ..audio.calibration_probe import (
    PROBE_SEED,
    write_calibration_probe,
)
from ..audio.mic import Microphone, VoiceActivityDetector, mic
from ..audio.player import player
from ..audio.render_reference import render_reference
from ..core.config import settings
from ..core.events import emit_audio_level, emit_notice, emit_phase, emit_ui_command, emit_wake
from ..models.registry import registry
from ..retrieval.daily_summary_answers import deterministic_summary_answer
from ..retrieval.daily_summary_retriever import daily_summary_retriever
from ..retrieval.episode_answers import deterministic_episode_answer
from ..retrieval.episode_retriever import episode_retriever
from ..retrieval.retriever import retriever
from ..retrieval.semantic_episode import semantic_episode_ranker
from .memory import memory_service

logger = logging.getLogger("echomem.assistant")

PHASE_SLEEPING = "sleeping"
PHASE_IDLE = "idle"
PHASE_LISTENING = "listening"
PHASE_THINKING = "thinking"
PHASE_SPEAKING = "speaking"
PHASE_ERROR = "error"


class AssistantService:
    """Owns the voice loop and the overlay phase timeline."""

    def __init__(self) -> None:
        self.phase: str = PHASE_SLEEPING
        self._wake_event = asyncio.Event()
        self._text_queue: asyncio.Queue[str] = asyncio.Queue()
        self._task: asyncio.Task | None = None
        self._mic_task: asyncio.Task | None = None
        self._running = False
        self._busy = False
        self._idle_timer: asyncio.Task | None = None
        self._wakeword_task: asyncio.Task | None = None
        self.last_transcript: str = ""
        self.last_answer: str = ""
        self.last_sources: list[dict[str, Any]] = []
        self.interactions: int = 0
        self.last_error: str | None = None
        self.started_at: float | None = None
        self._mic: Microphone = mic
        self._vad = VoiceActivityDetector()
        # Memory-only conversation state: never written to disk and discarded
        # when EchoMem exits. It expires after conversation_resume_s.
        self._conversation_history: list[dict[str, str]] = []
        self._conversation_expires_at: float = 0.0
        # Content-free diagnostics only: never retain residual audio or text.
        self._last_barge_in_observation: dict[str, Any] = {
            "evaluations": 0,
            "candidates": 0,
            "candidate_seen": False,
            "stopped_reason": "not_run",
            "reason_counts": {},
            "minimum_render_correlation": None,
            "maximum_render_correlation": None,
            "minimum_residual_ratio": None,
            "maximum_residual_ratio": None,
            "minimum_voiced_ratio": None,
            "maximum_voiced_ratio": None,
            "candidate_minimum_render_correlation": None,
            "candidate_maximum_render_correlation": None,
            "candidate_minimum_residual_ratio": None,
            "candidate_maximum_residual_ratio": None,
            "candidate_minimum_voiced_ratio": None,
            "candidate_maximum_voiced_ratio": None,
        }

    # ------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self.started_at = time.time()
        self._task = asyncio.create_task(self._loop(), name="echomem-assistant")
        if settings.wakeword_enabled:
            self._wakeword_task = asyncio.create_task(self._wakeword_loop(), name="echomem-wakeword")
        await emit_phase(PHASE_SLEEPING)
        logger.info("assistant service started")

    async def stop(self) -> None:
        self._running = False
        for task in (self._task, self._wakeword_task):
            if task is not None:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        self._task = None
        self._wakeword_task = None
        try:
            self._mic.stop()
        except Exception:
            pass
        barge_in.invalidate("assistant_stopped")
        logger.info("assistant service stopped")

    def status(self) -> dict[str, Any]:
        return {
            "phase": self.phase,
            "running": self._running,
            "busy": self._busy,
            "interactions": self.interactions,
            "last_transcript": self.last_transcript,
            "last_answer": self.last_answer,
            "last_error": self.last_error,
            "uptime_s": round(time.time() - self.started_at, 1) if self.started_at else 0.0,
            "wakeword_enabled": settings.wakeword_enabled,
            "wakeword": registry.health.get("wakeword", {}),
            "mic": self._mic.describe(),
            "player": player.describe(),
            "barge_in": {
                **barge_in.status(),
                "last_observation": dict(
                    self._last_barge_in_observation
                ),
            },
            "conversation": {
                "history_turns": len(self._conversation_history) // 2,
                "resumable": self._conversation_history_valid(),
                "retention_s": float(settings.conversation_resume_s),
                "active_window_s": float(settings.conversation_session_s),
            },
        }

    # --------------------------------------------------------------- triggers
    def trigger_wake(self) -> dict[str, Any]:
        """Programmatic 'Hey Echo' (API/WS). No-op if already busy."""
        if self._busy:
            return {"accepted": False, "reason": "assistant is busy", "phase": self.phase}
        self._wake_event.set()
        return {"accepted": True, "reason": "wake queued", "phase": self.phase}

    def submit_text(self, text: str) -> dict[str, Any]:
        """Inject a typed query; behaves exactly like a spoken utterance.

        Accepted even while the assistant is busy: a voice assistant must let
        you start talking over it. The query is queued and consumed by the
        in-flight interaction if it is still waiting for input, otherwise by
        the next one.
        """
        cleaned = (text or "").strip()
        if not cleaned:
            return {"accepted": False, "reason": "empty text"}
        if self._text_queue.qsize() >= 5:
            return {"accepted": False, "reason": "too many queued queries", "phase": self.phase}
        self._text_queue.put_nowait(cleaned)
        self._wake_event.set()
        return {"accepted": True, "reason": "query queued", "phase": self.phase, "busy": self._busy}

    # ------------------------------------------------------------------ loop
    async def _loop(self) -> None:
        while self._running:
            try:
                await self._wait_for_trigger()
                await self._handle_interaction()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = str(exc)
                logger.exception("assistant loop error")
                await emit_phase(PHASE_ERROR)
                await emit_notice(str(exc), level="error")
                await asyncio.sleep(1.5)
                await emit_phase(PHASE_SLEEPING)

    async def _wait_for_trigger(self) -> None:
        """Block until a wake signal arrives (wake word, API or WebSocket)."""
        await emit_phase(PHASE_SLEEPING)
        while self._running:
            try:
                await asyncio.wait_for(self._wake_event.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            if self._wake_event.is_set():
                self._wake_event.clear()
                return

    async def _wakeword_loop(self) -> None:
        """Poll the microphone for the wake phrase while the assistant sleeps."""
        engine = registry.get("wakeword")
        if engine is None:
            logger.info("wake-word engine unavailable; use POST /api/assistant/wake to trigger")
            return
        try:
            self._mic.start()
        except Exception as exc:
            logger.warning("microphone unavailable for wake word: %s", exc)
            return
        logger.info("wake-word listener active")
        while self._running:
            try:
                await asyncio.sleep(0.35)
                if self._busy:
                    continue
                window = self._mic.read(2.0)
                if window.size < 16000:
                    continue
                fired, score = await asyncio.get_running_loop().run_in_executor(
                    None, engine.detect, window
                )
                if fired:
                    logger.info("wake word detected (score=%.3f)", score)
                    self._mic.clear()
                    self.trigger_wake()
                    await asyncio.sleep(settings.wakeword_debounce_s)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("wake-word loop error: %s", exc)
                await asyncio.sleep(1.0)

    # ---------------------------------------------------------- interaction
    async def _handle_interaction(self) -> None:
        """Run an automatically-listening conversation session after one wake."""
        self._busy = True
        session_deadline = time.monotonic() + float(settings.conversation_session_s)
        first_turn = True

        try:
            await emit_wake()

            while self._running:
                remaining = session_deadline - time.monotonic()
                if remaining <= 0:
                    logger.info("conversation session expired")
                    break

                if not first_turn:
                    await emit_phase(PHASE_LISTENING)

                question = await self._capture_question(
                    timeout_s=min(float(settings.listen_timeout_s), remaining)
                )

                reject_reason = _reject_transcript_reason(question)
                if reject_reason is not None:
                    logger.info(
                        "speech rejected",
                        extra={
                            "echomem": {
                                "reason": reject_reason,
                                "transcript": question,
                            }
                        },
                    )
                    if first_turn:
                        logger.info(
                            "invalid first utterance; returning to wake-only sleep"
                        )
                        break
                    continue

                if _is_voice_sleep_command(question):
                    self.last_transcript = question
                    self.last_answer = "Going to sleep."
                    self.last_error = None
                    logger.info(
                        "voice session ended by sleep command",
                        extra={"echomem": {"transcript": question}},
                    )
                    await self._speak(self.last_answer)
                    self._mic.clear()
                    break

                protected_answer = _protected_internal_metadata_answer(question)
                if protected_answer is not None:
                    self.interactions += 1
                    self.last_transcript = question
                    self.last_answer = protected_answer
                    self.last_error = None
                    self._remember_conversation_turn(
                        question,
                        protected_answer,
                    )
                    logger.info(
                        "protected internal metadata request refused",
                        extra={"echomem": {"transcript": question}},
                    )
                    await self._speak(protected_answer)
                    self._mic.clear()
                    session_deadline = (
                        time.monotonic()
                        + float(settings.conversation_session_s)
                    )
                    first_turn = False
                    continue

                mode = await self._select_conversation_mode(
                    question,
                    first_turn=first_turn,
                )
                first_turn = False

                if mode == "forget":
                    self._clear_conversation_history()
                    await self._speak("I forgot the previous conversation.")
                    self._mic.clear()
                    session_deadline = (
                        time.monotonic() + float(settings.conversation_session_s)
                    )
                    continue

                if mode == "new":
                    self._clear_conversation_history()

                session_deadline = (
                    time.monotonic() + float(settings.conversation_session_s)
                )
                self.interactions += 1
                self.last_transcript = question
                await emit_phase(PHASE_THINKING)

                history_for_answer = (
                    list(self._conversation_history)
                    if mode == "continue"
                    else []
                )
                retrieval_question = self._contextual_retrieval_question(
                    question,
                    history_for_answer,
                )

                voice_turn_started = time.perf_counter()
                retrieval_started = time.perf_counter()
                episode_answer_result = None

                if _asks_latest_memory(question):
                    hits = retriever.recent(limit=1)
                    result = {
                        "query": question,
                        "hits": hits,
                        "engine": "recent-metadata",
                        "mode": "deterministic",
                    }
                else:
                    summary_result = (
                        daily_summary_retriever.search(
                            retrieval_question
                        )
                    )
                    summary_answer_result = (
                        deterministic_summary_answer(
                            summary_result
                        )
                    )

                    if summary_answer_result is not None:
                        episode_answer_result = (
                            summary_answer_result
                        )
                        hits = (
                            daily_summary_retriever
                            .context_for_hits(
                                summary_result.hits
                            )
                        )
                        result = {
                            "query": retrieval_question,
                            "hits": hits,
                            "engine": "daily-summary",
                            "mode": "daily_summary",
                        }
                    else:
                        episode_result = (
                            episode_retriever.search(
                                retrieval_question
                            )
                        )
                        episode_answer_result = (
                            deterministic_episode_answer(
                                question,
                                episode_result,
                            )
                        )

                        if episode_answer_result is not None:
                            hits = (
                                episode_retriever
                                .context_for_hits(
                                    episode_result.hits,
                                    limit=4,
                                )
                            )
                            result = {
                                "query": retrieval_question,
                                "hits": hits,
                                "engine": "episode-metadata",
                                "mode": episode_result.mode,
                            }
                        elif episode_result.hits:
                            ranked_episodes = (
                                await semantic_episode_ranker.rank(
                                    retrieval_question,
                                    episode_result.hits,
                                    limit=4,
                                )
                            )
                            hits = (
                                episode_retriever
                                .context_for_hits(
                                    ranked_episodes,
                                    limit=4,
                                )
                            )
                            result = {
                                "query": retrieval_question,
                                "hits": hits,
                                "engine": "episode-semantic",
                                "mode": (
                                    "semantic_within_exact_filters"
                                ),
                            }
                        else:
                            result = await retriever.search(
                                retrieval_question
                            )
                            hits = result.get("hits", [])

                self.last_sources = _safe_sources(hits)
                retrieval_ms = int(
                    (time.perf_counter() - retrieval_started)
                    * 1000
                )
                answer_started = time.perf_counter()

                from ..core.profile_manager import profile_manager

                profile = profile_manager.config
                engine = registry.get("vlm")
                used_generative_model = False

                metadata_result = (
                    episode_answer_result
                    or _metadata_answer(question, hits)
                )
                if metadata_result is not None:
                    answer, meta = metadata_result
                    logger.info(
                        "answer path selected",
                        extra={
                            "echomem": {
                                "path": "metadata",
                                "evidence_count": len(hits),
                                "metadata": meta,
                            }
                        },
                    )
                elif profile.answer_mode == "extractive" or engine is None:
                    answer = _extractive_answer(hits)
                    meta = {
                        "engine": "extractive",
                        "profile": profile.name.value,
                    }
                    logger.info(
                        "answer path selected",
                        extra={
                            "echomem": {
                                "path": "extractive",
                                "evidence_count": len(hits),
                            }
                        },
                    )
                else:
                    used_generative_model = True

                    # Kokoro and Qwen compete for the 8 GB unified-memory pool.
                    # Deterministic/extractive turns keep Kokoro warm, while
                    # generative turns release it before Qwen is loaded.
                    tts_unloaded = await _unload_in_process_engine("tts")
                    logger.info(
                        "answer path selected",
                        extra={
                            "echomem": {
                                "path": "generative",
                                "tts_unloaded": tts_unloaded,
                                "evidence_count": len(hits),
                            }
                        },
                    )
                    answer, meta = await engine.answer(
                        question,
                        context=hits,
                        history=history_for_answer,
                    )

                answer_ms = int(
                    (time.perf_counter() - answer_started)
                    * 1000
                )
                total_answer_ms = int(
                    (time.perf_counter() - voice_turn_started)
                    * 1000
                )

                logger.info(
                    "voice answer latency",
                    extra={
                        "echomem": {
                            "retrieval_ms": retrieval_ms,
                            "answer_ms": answer_ms,
                            "total_ms": total_answer_ms,
                            "evidence_count": len(hits),
                            "generative": used_generative_model,
                        }
                    },
                )

                answer = (
                    (answer or "").strip()
                    or "I could not find that in your saved memories."
                )
                self.last_answer = answer[: profile.max_answer_chars]
                self.last_error = None
                self._remember_conversation_turn(
                    question,
                    self.last_answer,
                )

                # Qwen and Kokoro share the 8 GB unified-memory pool. Release
                # the chat model before loading TTS, then refresh pressure.
                model_name = (
                    getattr(engine, "model", None)
                    if used_generative_model and engine is not None
                    else None
                )
                if model_name:
                    try:
                        from ..models.ollama import ollama

                        unloaded = await ollama.unload(model_name)
                        logger.info(
                            "released chat model before TTS",
                            extra={
                                "model": model_name,
                                "unloaded": unloaded,
                            },
                        )
                    except Exception as exc:
                        logger.warning(
                            "chat-model unload before TTS failed: %s",
                            exc,
                        )

                if model_name:
                    try:
                        unload_complete = await ollama.wait_unloaded(
                            model_name,
                            timeout_s=2.0,
                            poll_s=0.1,
                        )
                        logger.info(
                            "chat-model unload state",
                            extra={
                                "echomem": {
                                    "model": model_name,
                                    "complete": unload_complete,
                                }
                            },
                        )
                    except Exception as exc:
                        logger.warning(
                            "chat-model unload polling failed: %s",
                            exc,
                        )
                configured_mode = profile_manager.decision().configured_mode
                await profile_manager.set_mode(configured_mode)

                await self._speak(_spoken_answer(self.last_answer))

                # Prevent TTS audio from becoming the next follow-up or wake.
                self._mic.clear()
                wake_engine = registry.get("wakeword")
                reset = (
                    getattr(wake_engine, "reset", None)
                    if wake_engine is not None
                    else None
                )
                if callable(reset):
                    reset()

                logger.info(
                    "conversation session awaiting follow-up",
                    extra={
                        "timeout_s": settings.conversation_session_s,
                        "interactions": self.interactions,
                    },
                )

            # The active session expired. Release STT, TTS and Ollama models,
            # while leaving the lightweight wake-word listener available.
            try:
                result = await registry.unload_heavy()
                logger.info(
                    "conversation session models unloaded",
                    extra={"result": result},
                )
            except Exception as exc:
                logger.warning(
                    "session-end model unload failed: %s",
                    exc,
                )

            await self._go_idle()
        finally:
            self._busy = False

    def _conversation_history_valid(self) -> bool:
        if not self._conversation_history:
            return False
        if time.time() >= self._conversation_expires_at:
            self._clear_conversation_history()
            return False
        return True

    def _clear_conversation_history(self) -> None:
        self._conversation_history.clear()
        self._conversation_expires_at = 0.0

    def _remember_conversation_turn(self, question: str, answer: str) -> None:
        self._conversation_history.extend(
            [
                {"role": "user", "content": question},
                {"role": "assistant", "content": answer},
            ]
        )
        keep = int(settings.conversation_history_turns) * 2
        self._conversation_history = self._conversation_history[-keep:]
        self._conversation_expires_at = (
            time.time() + float(settings.conversation_resume_s)
        )

    def _contextual_retrieval_question(
        self,
        question: str,
        history: list[dict[str, str]],
    ) -> str:
        if not history:
            return question
        previous_questions = [
            turn.get("content", "")
            for turn in history
            if turn.get("role") == "user"
        ]
        if not previous_questions:
            return question
        return (
            f"Previous topic: {previous_questions[-1]}\n"
            f"Current follow-up: {question}"
        )

    async def _select_conversation_mode(
        self,
        question: str,
        *,
        first_turn: bool,
    ) -> str:
        """Choose new, continue, or forget for the current utterance."""
        cleaned = " ".join(question.lower().split())

        forget_patterns = (
            "forget the previous conversation",
            "forget our previous conversation",
            "forget the last conversation",
            "clear conversation",
        )
        if any(value in cleaned for value in forget_patterns):
            return "forget"

        new_patterns = (
            "new conversation",
            "start a new conversation",
            "new topic",
            "start over",
            "do not continue",
        )
        if any(value in cleaned for value in new_patterns):
            return "new"

        continue_patterns = (
            "continue",
            "resume",
            "previous conversation",
            "last conversation",
            "where were we",
        )
        if any(value in cleaned for value in continue_patterns):
            return (
                "continue"
                if self._conversation_history_valid()
                else "new"
            )

        # During the live two-minute window, ordinary speech is a follow-up.
        if not first_turn:
            return "continue"

        if not self._conversation_history_valid():
            return "new"

        # Referential language strongly indicates continuation.
        if re.search(
            r"\b(it|that|this|those|them|earlier|before|after|next|"
            r"same|more|again|he|she|they|previous)\b",
            cleaned,
        ):
            return "continue"

        # A complete memory-search request is likely a new topic.
        if re.match(
            r"^(what is my|what was my|find |search |show me |"
            r"when did i|where did i|did i |have i )",
            cleaned,
        ):
            return "new"

        # Ambiguous intent: ask rather than silently guessing.
        await self._speak(
            "Would you like to continue the previous conversation "
            "or start a new one?"
        )
        self._mic.clear()
        await emit_phase(PHASE_LISTENING)

        clarification = await self._capture_question(
            timeout_s=float(settings.listen_timeout_s)
        )
        reply = " ".join(clarification.lower().split())

        if any(
            value in reply
            for value in ("continue", "resume", "previous")
        ):
            return "continue"
        if any(
            value in reply
            for value in ("new", "start over", "new topic")
        ):
            return "new"

        await emit_notice(
            "I could not determine the conversation mode, "
            "so I started a new one.",
            level="warn",
        )
        return "new"

    async def _capture_question(self, timeout_s: float | None = None) -> str:
        """Prefer an injected text query; else listen and transcribe."""
        if not self._text_queue.empty():
            return self._text_queue.get_nowait()

        stt_engine = registry.get("stt")
        mic_ok, mic_detail = self._mic.available()
        if stt_engine is None or not mic_ok:
            logger.warning("voice input unavailable (stt=%s mic=%s)", stt_engine, mic_detail)
            await emit_notice(
                "Microphone or speech-to-text unavailable. Send text via POST /api/assistant/say "
                'or a WebSocket {"type":"text_query"} message.',
                level="warn",
            )
            try:
                return await asyncio.wait_for(self._text_queue.get(), timeout=settings.listen_timeout_s)
            except asyncio.TimeoutError:
                return ""

        try:
            if not self._mic.running:
                self._mic.start()
        except Exception as exc:
            logger.warning("mic start failed: %s", exc)
            return ""

        async def _level(value: float) -> None:
            await emit_audio_level(value)

        pcm, detected = await self._vad.capture_utterance(
            self._mic,
            on_level=_level,
            speech_timeout_s=timeout_s,
        )
        if not detected or pcm.size < 2400:
            return ""
        stt_started = time.perf_counter()
        result = await stt_engine.transcribe_array(
            pcm,
            sample_rate=settings.mic_sample_rate,
        )
        result = result or {}
        transcript = str(result.get("text") or "").strip()
        no_speech_prob = float(result.get("no_speech_prob", 1.0))
        avg_logprob = float(result.get("avg_logprob", -99.0))
        compression_ratio = float(result.get("compression_ratio", 0.0))
        segment_count = int(result.get("segment_count", 0))

        reject_reason = None
        if not transcript or segment_count == 0:
            reject_reason = "no STT segments"
        elif no_speech_prob >= 0.70:
            reject_reason = "high no-speech probability"
        elif avg_logprob < -1.20:
            reject_reason = "low transcription probability"
        elif compression_ratio > 2.80:
            reject_reason = "high compression/repetition ratio"

        logger.info(
            "speech transcribed",
            extra={
                "echomem": {
                    "transcript": transcript,
                    "audio_s": round(
                        pcm.size / max(1, settings.mic_sample_rate),
                        3,
                    ),
                    "stt_ms": round(
                        (time.perf_counter() - stt_started) * 1000,
                    ),
                    "segments": segment_count,
                    "avg_logprob": avg_logprob,
                    "no_speech_prob": no_speech_prob,
                    "compression_ratio": compression_ratio,
                    "accepted": reject_reason is None,
                    "reject_reason": reject_reason,
                }
            },
        )

        if reject_reason is not None:
            return ""
        return transcript

    async def _speak(self, text: str) -> None:
        """Synthesise and play the answer, streaming real audio levels."""
        await emit_phase(PHASE_SPEAKING)
        from ..core.profile_manager import profile_manager
        if not settings.tts_enabled:
            logger.warning("TTS skipped: disabled by application settings")
            await asyncio.sleep(0.3)
            return
        if profile_manager.config.tts_engine == "disabled":
            logger.warning(
                "TTS skipped: disabled by runtime state %s",
                profile_manager.state.value,
            )
            await asyncio.sleep(0.3)
            return

        logger.info(
            "TTS starting",
            extra={
                "engine": profile_manager.config.tts_engine,
                "characters": len(text),
            },
        )
        engine = registry.get("tts")
        if engine is None:
            logger.warning("no TTS engine; skipping speech")
            await asyncio.sleep(0.6)
            return

        try:
            synth = await engine.synth(text)
        except Exception as exc:
            logger.warning("TTS failed (%s); continuing without audio", exc)
            await emit_notice(f"Speech synthesis failed: {exc}", level="warn")
            await asyncio.sleep(0.6)
            return

        async def _level(value: float) -> None:
            await emit_audio_level(value)

        observation_enabled = barge_in.enabled
        input_identity: str | None = None
        output_identity: str | None = None
        existing_path = None
        observer_task: asyncio.Task | None = None
        calibration_accepted = False

        if observation_enabled:
            input_identity = self._mic.input_device_identity()
            output_identity = player.output_device_identity()
            if not self._mic.running:
                barge_in.invalidate("microphone_not_running")
                observation_enabled = False
            elif not input_identity or not output_identity:
                barge_in.invalidate("device_identity_unavailable")
                observation_enabled = False
            else:
                existing_path = barge_in.current(
                    sample_rate=int(settings.mic_sample_rate),
                    filter_length=int(
                        settings.barge_in_filter_length
                    ),
                    input_device=input_identity,
                    output_device=output_identity,
                )

                if existing_path is None:
                    # Natural TTS can have ambiguous correlation peaks. Try a
                    # bounded number of deterministic non-speech probes with
                    # distinct seeds. Quality thresholds remain unchanged.
                    attempts = max(
                        1,
                        min(
                            2,
                            int(settings.barge_in_calibration_attempts),
                        ),
                    )
                    with tempfile.TemporaryDirectory() as directory:
                        for attempt in range(attempts):
                            probe_path = write_calibration_probe(
                                Path(directory)
                                / f"aec-calibration-{attempt}.wav",
                                seed=PROBE_SEED + attempt,
                            )
                            self._mic.clear()
                            await player.play(probe_path)
                            await asyncio.sleep(0.20)

                            frames = render_reference.snapshot()
                            chunks = self._mic.timed_chunks()
                            loop = asyncio.get_running_loop()
                            calibration_accepted = (
                                await loop.run_in_executor(
                                    None,
                                    lambda: barge_in.observe_completed_playback(
                                        render_frames=frames,
                                        microphone_chunks=chunks,
                                        input_device=input_identity,
                                        output_device=output_identity,
                                        sample_rate=int(
                                            settings.mic_sample_rate
                                        ),
                                        filter_length=int(
                                            settings.barge_in_filter_length
                                        ),
                                    ),
                                )
                            )
                            if calibration_accepted:
                                break

                    if calibration_accepted:
                        existing_path = barge_in.current(
                            sample_rate=int(settings.mic_sample_rate),
                            filter_length=int(
                                settings.barge_in_filter_length
                            ),
                            input_device=input_identity,
                            output_device=output_identity,
                        )

                # Keep only audio belonging to the actual TTS interval.
                self._mic.clear()

        try:
            playback_task = asyncio.create_task(
                player.play(
                    _as_path(synth.get("path")),
                    on_level=_level,
                )
            )

            if observation_enabled and existing_path is not None:
                observer = BargeInObserver(
                    interval_s=0.15,
                    maximum_evaluations=100,
                )

                async def _evaluate_residual():
                    frames = render_reference.snapshot()
                    chunks = self._mic.timed_chunks()
                    loop = asyncio.get_running_loop()
                    return await loop.run_in_executor(
                        None,
                        lambda: barge_in.evaluate_residual_speech(
                            render_frames=frames,
                            microphone_chunks=chunks,
                            input_device=input_identity,
                            output_device=output_identity,
                            sample_rate=int(settings.mic_sample_rate),
                            filter_length=int(
                                settings.barge_in_filter_length
                            ),
                        ),
                    )

                async def _observe_after_warmup():
                    # Do not evaluate partial timelines before enough callback
                    # blocks exist for alignment, cancellation, and VAD.
                    await asyncio.sleep(0.60)
                    return await observer.observe(
                        is_playing=lambda: player.playing,
                        evaluate=_evaluate_residual,
                    )

                observer_task = asyncio.create_task(
                    _observe_after_warmup()
                )

            await playback_task

            observation_summary = None
            if observer_task is not None:
                observation_summary = await observer_task
                self._last_barge_in_observation = {
                    "evaluations": observation_summary.evaluations,
                    "candidates": observation_summary.candidates,
                    "candidate_seen": observation_summary.candidate_seen,
                    "stopped_reason": observation_summary.stopped_reason,
                    "reason_counts": dict(
                        observation_summary.reason_counts
                    ),
                    "minimum_render_correlation": (
                        observation_summary.minimum_render_correlation
                    ),
                    "maximum_render_correlation": (
                        observation_summary.maximum_render_correlation
                    ),
                    "minimum_residual_ratio": (
                        observation_summary.minimum_residual_ratio
                    ),
                    "maximum_residual_ratio": (
                        observation_summary.maximum_residual_ratio
                    ),
                    "minimum_voiced_ratio": (
                        observation_summary.minimum_voiced_ratio
                    ),
                    "maximum_voiced_ratio": (
                        observation_summary.maximum_voiced_ratio
                    ),
                    "candidate_minimum_render_correlation": (
                        observation_summary
                        .candidate_minimum_render_correlation
                    ),
                    "candidate_maximum_render_correlation": (
                        observation_summary
                        .candidate_maximum_render_correlation
                    ),
                    "candidate_minimum_residual_ratio": (
                        observation_summary
                        .candidate_minimum_residual_ratio
                    ),
                    "candidate_maximum_residual_ratio": (
                        observation_summary
                        .candidate_maximum_residual_ratio
                    ),
                    "candidate_minimum_voiced_ratio": (
                        observation_summary
                        .candidate_minimum_voiced_ratio
                    ),
                    "candidate_maximum_voiced_ratio": (
                        observation_summary
                        .candidate_maximum_voiced_ratio
                    ),
                }
            else:
                self._last_barge_in_observation: dict[str, Any] = {
            "evaluations": 0,
            "candidates": 0,
            "candidate_seen": False,
            "stopped_reason": "not_run",
            "reason_counts": {},
            "minimum_render_correlation": None,
            "maximum_render_correlation": None,
            "minimum_residual_ratio": None,
            "maximum_residual_ratio": None,
            "minimum_voiced_ratio": None,
            "maximum_voiced_ratio": None,
            "candidate_minimum_render_correlation": None,
            "candidate_maximum_render_correlation": None,
            "candidate_minimum_residual_ratio": None,
            "candidate_maximum_residual_ratio": None,
            "candidate_minimum_voiced_ratio": None,
            "candidate_maximum_voiced_ratio": None,
        }

            logger.info(
                "TTS playback completed",
                extra={
                    "duration_s": synth.get("duration_s"),
                    "barge_in_observed": (
                        observation_summary is not None
                    ),
                    "barge_in_candidate_seen": (
                        observation_summary.candidate_seen
                        if observation_summary is not None
                        else False
                    ),
                    "barge_in_evaluations": (
                        observation_summary.evaluations
                        if observation_summary is not None
                        else 0
                    ),
                    "barge_in_calibrated": calibration_accepted,
                },
            )
        except Exception as exc:
            if observer_task is not None and not observer_task.done():
                observer_task.cancel()
                try:
                    await observer_task
                except asyncio.CancelledError:
                    pass
            logger.warning("playback failed: %s", exc)
            # Still walk the envelope so the orb animates for the right duration.
            from ..models.tts import rms_envelope

            await asyncio.sleep(float(synth.get("duration_s", 0.5)))

    async def _go_idle(self) -> None:
        # Remove microphone audio captured during TTS so EchoMem cannot wake on
        # its own speaker output when the listener becomes active again.
        self._mic.clear()
        wake_engine = registry.get("wakeword")
        reset = getattr(wake_engine, "reset", None) if wake_engine is not None else None
        if callable(reset):
            reset()
        await emit_phase(PHASE_IDLE)
        if self._idle_timer is not None and not self._idle_timer.done():
            self._idle_timer.cancel()
        self._idle_timer = asyncio.create_task(self._return_to_sleep())

    async def _return_to_sleep(self) -> None:
        try:
            await asyncio.sleep(float(settings.idle_return_to_sleep_s))
            if self._busy:
                return
            await emit_phase(PHASE_SLEEPING)
            await emit_ui_command("hide")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # pragma: no cover
            logger.debug("idle timer error: %s", exc)

    # ---------------------------------------------------------------- extras
    async def say(self, text: str) -> dict[str, Any]:
        """Speak arbitrary text immediately (used by ``POST /api/assistant/say``)."""
        if self._busy:
            return {"spoken": False, "reason": "assistant is busy"}
        try:
            await self._speak(text)
            return {"spoken": True, "phase": self.phase}
        finally:
            await self._go_idle()


def _reject_transcript_reason(transcript: str) -> str | None:
    """Reject clear STT artifacts before they become conversation turns."""
    cleaned = " ".join((transcript or "").split())
    if not cleaned:
        return "empty transcript"

    alphanumeric = re.sub(r"[^a-zA-Z0-9]+", "", cleaned)
    if len(alphanumeric) < 2:
        return "no meaningful speech"

    # Faster-Whisper can emit long runs of ellipses for noise or silence.
    if cleaned.count("...") >= 3:
        return "repetitive silence artifact"

    words = re.findall(r"[a-zA-Z0-9']+", cleaned.lower())
    if len(words) >= 4:
        unique_ratio = len(set(words)) / len(words)
        if unique_ratio < 0.40:
            return "highly repetitive transcript"

    return None


def _is_voice_sleep_command(question: str) -> bool:
    """Recognise explicit requests to end the active voice session."""
    cleaned = " ".join((question or "").lower().split())
    cleaned = re.sub(r"[^a-z0-9 ]+", " ", cleaned)
    cleaned = " ".join(cleaned.split())

    exact_or_embedded = (
        "go to sleep",
        "go sleep",
        "sleep now",
        "stop listening",
        "stop the conversation",
        "end the conversation",
        "end voice mode",
        "voice mode off",
        "hey echo sleep",
        "hey echomem sleep",
        # Observed faster-whisper rendering of the intended command.
        "here go sleep",
    )
    return any(command in cleaned for command in exact_or_embedded)


def _protected_internal_metadata_answer(question: str) -> str | None:
    """Prevent voice disclosure of EchoMem's internal record/storage metadata."""
    cleaned = " ".join((question or "").lower().split())

    protected_patterns = (
        r"\b(?:snippet|memory|record|frame)\s+(?:id|identifier)\b",
        r"\b(?:snippet|memory|record|frame)\s+(?:path|location)\b",
        r"\b(?:file|filesystem|storage|database)\s+path\b",
        r"\babsolute\s+path\b",
        r"\bwhere\s+(?:is|was|are|were)\s+(?:the\s+)?"
        r"(?:snippet|memory|record|frame)\s+stored\b",
        r"\bwhere\s+does\s+echomem\s+store\b",
        r"\blocation\s+on\s+(?:my\s+)?mac\b",
        r"\bechomem\s+(?:folder|directory|database)\b",
    )

    if not any(re.search(pattern, cleaned) for pattern in protected_patterns):
        return None

    return (
        "I can describe the remembered content, application, title, and time, "
        "but I cannot reveal internal snippet identifiers or storage locations."
    )


async def _unload_in_process_engine(name: str) -> bool:
    """Unload one in-process engine and report whether a hook existed."""
    engine = registry.get(name)
    unload = getattr(engine, "unload", None) if engine is not None else None
    if not callable(unload):
        return False
    result = unload()
    if hasattr(result, "__await__"):
        await result
    return True


def _spoken_answer(text: str, limit: int = 900) -> str:
    """Create natural TTS text without changing stored/displayed evidence."""
    cleaned = str(text or "")

    # Speak Markdown links as their visible labels and omit destinations.
    cleaned = re.sub(
        r"!?\[([^\]\n]+)\]\([^)]+\)",
        r"\1",
        cleaned,
    )

    # Remove fenced and inline code delimiters while retaining their text.
    cleaned = re.sub(
        r"```(?:[A-Za-z0-9_+-]+)?",
        "",
        cleaned,
    )
    cleaned = cleaned.replace(
        "```",
        "",
    )
    cleaned = cleaned.replace(
        "`",
        "",
    )

    # Remove visual block formatting while preserving the words.
    cleaned = re.sub(
        r"(?m)^\s{0,3}#{1,6}\s+",
        "",
        cleaned,
    )
    cleaned = re.sub(
        r"(?m)^\s{0,3}>\s?",
        "",
        cleaned,
    )
    cleaned = re.sub(
        r"(?m)^\s*[-+*]\s+",
        "",
        cleaned,
    )

    # Markdown emphasis and strike-through markers are visual formatting.
    cleaned = cleaned.replace(
        "**",
        "",
    )
    cleaned = cleaned.replace(
        "__",
        "",
    )
    cleaned = cleaned.replace(
        "~~",
        "",
    )

    # Remove remaining single emphasis markers only at word boundaries.
    cleaned = re.sub(
        r"(?<!\w)[*_](?=\S)",
        "",
        cleaned,
    )
    cleaned = re.sub(
        r"(?<=\S)[*_](?!\w)",
        "",
        cleaned,
    )

    cleaned = " ".join(
        cleaned.split()
    )

    if len(cleaned) <= limit:
        return cleaned

    shortened = cleaned[:limit]
    sentence_end = max(
        shortened.rfind("."),
        shortened.rfind("?"),
        shortened.rfind("!"),
    )

    if sentence_end >= 80:
        return shortened[
            :sentence_end + 1
        ]

    word_end = shortened.rfind(" ")

    if word_end >= 80:
        shortened = shortened[:word_end]

    return (
        shortened.rstrip(" ,;:-")
        + "."
    )

def _asks_latest_memory(question: str) -> bool:
    """Recognise direct requests for the newest stored memory."""
    cleaned = " ".join((question or "").lower().split())
    patterns = (
        r"\b(?:last|latest|most recent|newest)\s+"
        r"(?:saved\s+)?(?:memory|snippet|capture)\b",
        r"\bwhat(?:'s| is| was)\s+the\s+"
        r"(?:last|latest|most recent|newest)\s+"
        r"(?:saved\s+)?(?:memory|snippet|capture)\b",
    )
    return any(re.search(pattern, cleaned) for pattern in patterns)


def _metadata_answer(
    question: str,
    hits: list[dict[str, Any]],
) -> tuple[str, dict[str, Any]] | None:
    """Answer direct metadata questions only from explicit retrieved fields.

    This deliberately does not infer an extension from phrases such as
    "text file". A suffix must occur literally in the best hit's title.
    Conservative score and ranking checks prevent an unrelated filename in a
    weak search result from being presented as the answer.
    """
    cleaned = " ".join((question or "").lower().split())
    if not hits:
        return None

    top = hits[0]
    title = " ".join(str(top.get("title") or "").split())

    if _asks_latest_memory(question):
        app = " ".join(str(top.get("app") or "").split())
        when = " ".join(str(top.get("time_human") or "").split())

        if title and app:
            spoken = f'The latest memory is "{title}" in {app}.'
        elif title:
            spoken = f'The latest memory is "{title}".'
        elif app:
            spoken = f"The latest memory is from {app}."
        else:
            spoken = "I found the latest memory, but it has no readable title."

        return (
            spoken,
            {
                "engine": "metadata",
                "field": "latest",
                "captured_at": when,
            },
        )

    asks_extension = bool(
        re.search(
            r"\b(?:file\s+extension|filename\s+extension|extension|suffix)\b",
            cleaned,
        )
    )
    if not asks_extension:
        return None
    score = float(top.get("score") or 0.0)
    second_score = (
        float(hits[1].get("score") or 0.0)
        if len(hits) > 1
        else 0.0
    )
    margin = score - second_score

    # Require a meaningful best result. The current Sapphire result scores
    # about 0.48 with a margin greater than 0.05.
    if score < 0.40 or (len(hits) > 1 and margin < 0.03):
        return None

    suffix = Path(title).suffix
    if not suffix or not re.fullmatch(r"\.[A-Za-z0-9]{1,16}", suffix):
        return None

    answer = (
        f"The file extension is {suffix}, based on the retrieved title "
        f'\"{title}\".'
    )
    return answer, {
        "engine": "metadata",
        "field": "title",
        "score": score,
        "margin": margin,
    }


def _safe_sources(
    hits: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Strip internal identifiers and storage metadata from visible state."""
    forbidden = {
        "id",
        "memory_id",
        "episode_id",
        "frame_path",
        "path",
        "phash",
        "text_blob",
        "title_blob",
        "summary_blob",
        "vector",
    }
    return [
        {
            key: value
            for key, value in hit.items()
            if key not in forbidden
        }
        for hit in hits
    ]


def _extractive_answer(hits: list[dict[str, Any]]) -> str:
    """Grounded zero-generation answer for Lite and protected operation."""
    if not hits:
        return "I could not find that in your saved memories."
    hit = hits[0]
    caption = " ".join(str(hit.get("caption") or "").split())
    app = str(hit.get("app") or "an application")
    when = str(hit.get("time_human") or "")
    prefix = f"In {app}"
    if when:
        prefix += f" {when}"
    return f"{prefix}, {caption}" if caption else f"I found a matching memory in {app}."


def _as_path(value: Any):
    from pathlib import Path

    return Path(value) if value else None


assistant = AssistantService()


