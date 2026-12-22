"""Memory ingest service — the write path shared by capture and the REST API.

One frame becomes one memory:

    grab → pHash change check → privacy gate → VLM caption → embed → store
                                     │
                                     └── drop (never persisted, reason logged)

Everything sensitive is dropped *before* it reaches the embedder, so a secret
can never be recovered from the vector index either.
"""

from __future__ import annotations

import logging
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from ..core.config import settings
from ..models.registry import registry
from ..privacy.gate import gate
from ..storage.db import db
from ..storage.crypto import vault
from ..storage.vector import store
from .capture_entities import capture_entity_indexer
from .day_maintenance import day_maintenance_service
from .episode_service import episode_service

logger = logging.getLogger("echomem.memory")


class MemoryService:
    """Owns the capture → memory write path."""

    # ---------------------------------------------------------------- ingest
    async def ingest_frame(
        self,
        frame_path: Path | str,
        app: str = "",
        title: str = "",
        phash: str = "",
        image: Any = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """Caption, embed and store one frame. Returns a status dict."""
        frame_path = Path(frame_path)
        if not frame_path.exists():
            raise FileNotFoundError(f"frame not found: {frame_path}")

        started = time.perf_counter()
        memory_id = uuid.uuid4().hex
        ts = time.time()
        day = datetime.fromtimestamp(ts).strftime("%Y-%m-%d")

        # Never degrade requested encryption into plaintext storage. Capture is
        # allowed only after the vault is unlocked when either persisted asset
        # is configured to be encrypted.
        # Every retained memory may contain a window title, and titles are
        # always encrypted. Require the vault before OCR, VLM, embedding, or
        # any persistent write regardless of optional frame/text settings.
        encryption_required = True
        if encryption_required and not vault.is_unlocked:
            _safe_unlink(frame_path)
            db.log_event("frame_dropped", "vault locked; encrypted storage required")
            return {
                "id": memory_id,
                "stored": False,
                "dropped": True,
                "reason": "vault locked; encrypted storage required",
                "latency_ms": int((time.perf_counter() - started) * 1000),
            }

        # OCR runs before any generative model so deterministic secret checks
        # protect every profile, including 4 GB Lite.
        from ..core.profile_manager import profile_manager
        profile = profile_manager.config
        ocr_engine = registry.get("ocr")
        if ocr_engine is None:
            # Fail closed: without OCR we cannot safely inspect visible secrets.
            _safe_unlink(frame_path)
            return {"id": memory_id, "stored": False, "dropped": True,
                    "reason": "deterministic OCR unavailable — failing closed",
                    "latency_ms": int((time.perf_counter() - started) * 1000)}
        ocr = await ocr_engine.extract(frame_path)
        ocr_text = ocr.text

        decision = gate.check_context(app, title, ocr_text)
        if not decision.allowed:
            db.upsert_memory({"id": memory_id, "ts": ts, "day": day, "app": app,
                "title": "", "title_blob": None, "caption": "", "phash": phash,
                "frame_path": "", "encrypted": 0, "sensitive": 1, "dropped": 1,
                "drop_reason": decision.reason, "engine": "privacy-gate",
                "duration_ms": int((time.perf_counter() - started) * 1000)})
            db.log_event("frame_dropped", decision.reason)
            _safe_unlink(frame_path)
            return {"id": memory_id, "stored": False, "dropped": True,
                    "reason": decision.reason, "matched_rules": decision.matched_rules,
                    "latency_ms": int((time.perf_counter() - started) * 1000)}

        meta: dict[str, Any] = {"text": ocr_text, "ocr_engine": ocr.engine}
        vision = registry.get("vlm")
        if profile_manager.allows_background_vlm() and vision is not None:
            # VLM can only make privacy stricter; deterministic OCR already ran.
            if settings.capture_use_vlm_privacy:
                semantic = await gate.evaluate(str(frame_path), app, title, ocr_text)
                if not semantic.allowed:
                    db.log_event("frame_dropped", semantic.reason)
                    _safe_unlink(frame_path)
                    return {"id": memory_id, "stored": False, "dropped": True,
                            "reason": semantic.reason, "matched_rules": semantic.matched_rules,
                            "latency_ms": int((time.perf_counter() - started) * 1000)}
            caption, vlm_meta = await vision.caption(frame_path, hint=f"{app} {title}".strip())
            meta.update(vlm_meta)
            caption = (caption or "").strip()
            engine_name = getattr(vision, "name", "vlm")
            model_name = getattr(vision, "model", "")
        else:
            # Lite/protected mode remains useful without a resident VLM.
            compact = " ".join(ocr_text.split())[:1200]
            caption = f"{app or 'Application'} — {title or 'screen'}"
            if compact:
                caption += f": {compact}"
            engine_name = ocr.engine
            model_name = ""

        if not caption:
            caption = f"Screen activity in {app or 'an application'}."
        final_check = gate.check_context(app, title, f"{caption} {ocr_text}")
        if not final_check.allowed:
            db.log_event("frame_dropped", "post-caption deterministic rule")
            _safe_unlink(frame_path)
            return {"id": memory_id, "stored": False, "dropped": True,
                    "reason": "post-caption deterministic privacy match",
                    "matched_rules": final_check.matched_rules,
                    "latency_ms": int((time.perf_counter() - started) * 1000)}

        # ------------------------------------------------------------ embed
        vector, embed_mode = await registry.embed_one(f"{app} {title} {caption} {ocr_text}".strip())

        # ------------------------------------------------------------ store
        frame_final = str(frame_path)
        encrypted = 0
        if settings.capture_store_frames and settings.encrypt_frames_at_rest and vault.is_unlocked:
            try:
                enc_path = vault.encrypt_file(frame_path)
                _safe_unlink(frame_path)
                frame_final = str(enc_path)
                encrypted = 1
            except Exception as exc:
                logger.error("frame encryption failed; dropping frame: %s", exc)
                _safe_unlink(frame_path)
                return {
                    "id": memory_id, "stored": False, "dropped": True,
                    "reason": "frame encryption failed; plaintext storage refused",
                    "latency_ms": int((time.perf_counter() - started) * 1000),
                }
        elif not settings.capture_store_frames:
            _safe_unlink(frame_path)
            frame_final = ""

        text_blob = None
        if settings.encrypt_text_at_rest:
            try:
                text_blob = vault.encrypt_text(caption)
            except Exception as exc:
                logger.error(
                    "text encryption failed; refusing plaintext storage: %s",
                    exc,
                )
                _safe_unlink(Path(frame_final))
                return {
                    "id": memory_id,
                    "stored": False,
                    "dropped": True,
                    "reason": (
                        "text encryption failed; plaintext storage refused"
                    ),
                    "latency_ms": int(
                        (time.perf_counter() - started) * 1000
                    ),
                }

        retained_title = title or (meta.get("title") or "")
        try:
            title_blob = (
                vault.encrypt_text(str(retained_title))
                if retained_title
                else None
            )
        except Exception as exc:
            logger.error(
                "title encryption failed; refusing plaintext storage: %s",
                exc,
            )
            _safe_unlink(Path(frame_final))
            return {
                "id": memory_id,
                "stored": False,
                "dropped": True,
                "reason": (
                    "title encryption failed; plaintext storage refused"
                ),
                "latency_ms": int(
                    (time.perf_counter() - started) * 1000
                ),
            }

        duration_ms = int((time.perf_counter() - started) * 1000)
        memory_row = {
            "id": memory_id,
            "ts": ts,
            "day": day,
            "app": app or (meta.get("app") or ""),
            "title": "",
            "title_blob": title_blob,
            "caption": "" if text_blob else caption,
            "text_blob": text_blob,
            "phash": phash,
            "frame_path": frame_final,
            "encrypted": encrypted,
            "sensitive": 0,
            "dropped": 0,
            "drop_reason": None,
            "engine": f"{engine_name}:{embed_mode}",
            "model": model_name,
            "duration_ms": duration_ms,
        }

        try:
            db.upsert_memory(memory_row)
        except Exception as exc:
            logger.error(
                "SQLite memory write failed: %s",
                type(exc).__name__,
            )
            if frame_final:
                _safe_unlink(Path(frame_final))
            db.log_event(
                "memory_write_failed",
                type(exc).__name__,
            )
            return {
                "id": memory_id,
                "stored": False,
                "dropped": True,
                "reason": "metadata storage failed",
                "latency_ms": int(
                    (time.perf_counter() - started)
                    * 1000
                ),
            }

        try:
            store.add(
                [
                    {
                        "id": memory_id,
                        "vector": vector,
                        "ts": ts,
                        "day": day,
                        "app": app,
                    }
                ]
            )
        except Exception as exc:
            logger.error(
                "vector memory write failed: %s",
                type(exc).__name__,
            )

            # Compensate the earlier SQLite write so callers never observe a
            # retained memory that cannot participate in semantic retrieval.
            compensation_error: str | None = None
            try:
                removed = db.delete_memory(memory_id)
            except Exception as compensation_exc:
                removed = False
                compensation_error = type(
                    compensation_exc
                ).__name__

            if frame_final:
                _safe_unlink(Path(frame_final))

            db.log_event(
                "vector_write_failed",
                type(exc).__name__,
            )

            if not removed:
                try:
                    db.enqueue_storage_repair(
                        repair_type=(
                            "sqlite_without_vector"
                        ),
                        memory_id=memory_id,
                        error_type=(
                            compensation_error
                            or "compensation_incomplete"
                        ),
                    )
                except Exception as queue_exc:
                    logger.critical(
                        "storage repair queue failed: %s",
                        type(queue_exc).__name__,
                    )

                logger.critical(
                    "vector-write compensation incomplete"
                )

            return {
                "id": memory_id,
                "stored": False,
                "dropped": True,
                "reason": "vector storage failed",
                "latency_ms": int(
                    (time.perf_counter() - started)
                    * 1000
                ),
            }

        db.log_event(
            "frame_stored",
            str(app or "application"),
        )

        entity_indexed = False
        try:
            entity_result = (
                capture_entity_indexer.index_approved_memory(
                    memory_id=memory_id,
                    app=app,
                    title=str(retained_title),
                    created_at=ts,
                )
            )
            entity_indexed = bool(
                entity_result.indexed
            )
        except Exception as exc:
            # The retained memory remains valid. Record only the exception
            # class and retry through a future maintenance/backfill pass.
            logger.error(
                "entity indexing failed: %s",
                type(exc).__name__,
            )
            db.log_event(
                "entity_index_failed",
                type(exc).__name__,
            )

        episode_updated = False
        episode_count = 0
        try:
            episode_result = episode_service.rebuild_day(day)
            episode_updated = True
            episode_count = int(
                episode_result["episodes"]
            )
        except Exception as exc:
            # The memory and vector are already safely stored. Leave the prior
            # day episode set intact and retry on the next retained capture.
            logger.error(
                "episode maintenance failed: %s",
                type(exc).__name__,
            )
            db.log_event(
                "episode_rebuild_failed",
                type(exc).__name__,
            )

        return {
            "id": memory_id,
            "stored": True,
            "dropped": False,
            "caption": caption,
            "app": app,
            "title": title,
            "ocr_text": ocr_text,
            "phash": phash,
            "frame_path": frame_final,
            "encrypted": bool(encrypted),
            "embed_mode": embed_mode,
            "vector_dim": len(vector),
            "entity_indexed": entity_indexed,
            "episode_updated": episode_updated,
            "episode_count": episode_count,
            "latency_ms": duration_ms,
        }

    # ----------------------------------------------------------------- CRUD
    def get(self, memory_id: str) -> dict[str, Any] | None:
        record = db.get_memory(memory_id)
        if not record:
            return None
        if record.get("text_blob"):
            try:
                record["caption"] = vault.decrypt_text(record["text_blob"])
            except Exception:
                record["caption"] = "[encrypted — unlock the vault to read]"
        if record.get("title_blob"):
            try:
                record["title"] = vault.decrypt_text(
                    record["title_blob"]
                )
            except Exception:
                record["title"] = (
                    "[encrypted — unlock the vault to read]"
                )
        return record

    def delete(self, memory_id: str) -> bool:
        record = db.get_memory(memory_id)
        if record is None:
            return False

        day = str(record.get("day") or "")
        if day:
            db.enqueue_day_maintenance(
                day=day,
                reason="memory_deleted",
            )

        vector_removed = store.delete(memory_id)

        try:
            removed = db.delete_memory(memory_id)
        except Exception as exc:
            removed = False
            if not vector_removed:
                logger.error(
                    "memory deletion failed: %s",
                    type(exc).__name__,
                )
            else:
                # The vector is gone but SQLite remains. Startup reconciliation
                # will remove the inconsistent metadata row.
                db.enqueue_storage_repair(
                    repair_type="sqlite_without_vector",
                    memory_id=memory_id,
                    error_type=type(exc).__name__,
                )

        if not removed:
            return False

        db.log_event(
            "memory_deleted",
            "memory deleted",
        )

        if day and vault.is_unlocked:
            maintenance = (
                day_maintenance_service.process_pending()
            )
            if maintenance["failed"]:
                logger.error(
                    "day maintenance incomplete after deletion"
                )

        return True

    def wipe(self) -> dict[str, Any]:
        frame_paths = db.list_persisted_frame_paths()

        frame_failures = 0
        frames_deleted = 0

        for value in frame_paths:
            path = Path(value)
            try:
                existed = path.exists()
                path.unlink(missing_ok=True)
                if existed:
                    frames_deleted += 1
            except Exception:
                frame_failures += 1

        # Do not erase metadata while encrypted frame deletion is incomplete;
        # retained paths allow the operation to be retried safely.
        if frame_failures:
            raise RuntimeError(
                "encrypted frame deletion is incomplete"
            )

        counts = db.wipe_memory_state()

        try:
            store.wipe()
        except Exception as exc:
            # SQLite evidence is already erased. Persist a global marker so
            # startup remains blocked until stale vector rows are removed.
            db.enqueue_storage_repair(
                repair_type="vector_wipe_required",
                memory_id="*",
                error_type=type(exc).__name__,
            )
            logger.critical(
                "vector wipe incomplete: %s",
                type(exc).__name__,
            )
            raise RuntimeError(
                "vector storage wipe is incomplete"
            ) from exc

        return {
            "deleted": counts["memories"],
            "episodes_deleted": counts["episodes"],
            "memberships_deleted": counts["memberships"],
            "entities_deleted": counts["entities"],
            "summaries_deleted": counts[
                "daily_summaries"
            ],
            "frames_deleted": frames_deleted,
            "vector_rows": store.count(),
        }

    def stats(self) -> dict[str, Any]:
        data = db.stats()
        data["vector_rows"] = store.count()
        data["vector_store"] = store.health()
        return data

    def list(self, limit: int = 50, offset: int = 0, app: str | None = None, day: str | None = None):
        rows = db.list_memories(limit=limit, offset=offset, app=app, day=day)
        for row in rows:
            if row.get("text_blob"):
                try:
                    row["caption"] = vault.decrypt_text(row["text_blob"])
                except Exception:
                    row["caption"] = "[encrypted]"
            if row.get("title_blob"):
                try:
                    row["title"] = vault.decrypt_text(
                        row["title_blob"]
                    )
                except Exception:
                    row["title"] = "[encrypted]"
        return rows


def _safe_unlink(path: Path) -> None:
    try:
        Path(path).unlink(missing_ok=True)
    except Exception:  # pragma: no cover - filesystem race
        pass


memory_service = MemoryService()




