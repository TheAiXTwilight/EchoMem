"""Runtime settings and vault (master password) endpoints."""

from __future__ import annotations

import logging
from typing import Literal

from pydantic import BaseModel

from fastapi import APIRouter, HTTPException

from ..core.config import settings
from ..core.profile_manager import profile_manager
from ..storage.db import db
from ..storage.crypto import (
    VaultLockedError,
    VaultUninitialisedError,
    WrongPasswordError,
    vault,
)
from ..storage.vector import store
from .schemas import ChangePasswordRequest, SettingsPatch, UnlockRequest, VaultStatus

logger = logging.getLogger("echomem.api.settings")

router = APIRouter(prefix="/api", tags=["settings"])


class ProfileSelection(BaseModel):
    mode: Literal["auto", "lite", "balanced", "performance"]


@router.get("/system/profile")
async def system_profile() -> dict:
    return profile_manager.describe()


@router.put("/system/profile")
async def select_profile(payload: ProfileSelection) -> dict:
    result = await profile_manager.set_mode(payload.mode)
    db.set_setting("hardware_profile", payload.mode)
    from ..models.registry import registry
    await registry.apply_profile()
    return result


@router.get("/system/resources")
async def system_resources() -> dict:
    return profile_manager.describe()["system"]


# Runtime-overridable keys (everything else is env-only, by design).
TUNABLE = {
    "tts_voice": str,
    "tts_speed": float,
    "tts_enabled": bool,
    "wakeword_enabled": bool,
    "wakeword_threshold": float,
    "capture_enabled": bool,
    "capture_interval_s": float,
    "capture_use_vlm_privacy": bool,
    "retrieval_top_k": int,
    "idle_return_to_sleep_s": float,
    "encrypt_frames_at_rest": bool,
    "encrypt_text_at_rest": bool,
    "max_answer_chars": int,
}


def restore_persisted_settings() -> dict[str, object]:
    """Apply validated database overrides before startup services begin.

    Environment and ``.env`` values remain the base configuration. Only keys
    explicitly exposed through ``TUNABLE`` may be restored from SQLite; unknown
    or malformed persisted values are ignored rather than breaking startup.
    """
    restored: dict[str, object] = {}
    for key, value in db.all_settings().items():
        cast = TUNABLE.get(key)
        if cast is None:
            continue
        try:
            coerced = _to_bool(value) if cast is bool else cast(value)
        except (TypeError, ValueError) as exc:
            logger.warning("ignored invalid persisted setting %s=%r: %s", key, value, exc)
            continue
        setattr(settings, key, coerced)
        restored[key] = coerced
    return restored


# ---------------------------------------------------------------------- vault
@router.get("/unlock/status", response_model=VaultStatus)
async def vault_status() -> VaultStatus:
    data = vault.status()
    return VaultStatus(
        initialised=bool(data["initialised"]),
        unlocked=bool(data["unlocked"]),
        required=bool(data["required"]),
        cipher=str(data["cipher"]),
        kdf=str(data["kdf"]),
        iterations=int(data["iterations"]),
    )


@router.post("/unlock")
async def unlock(payload: UnlockRequest) -> dict:
    """Unlock (or, on first run, create) the encrypted vault."""
    try:
        if not vault.is_initialised:
            vault.initialise(payload.password)
            created = True
        else:
            vault.unlock(payload.password)
            created = False

        # Encrypt legacy retained titles and permanently remove titles from
        # dropped/sensitive audit rows after every successful unlock. The
        # operation is interruption-safe and idempotent.
        from ..services.title_security import title_security

        title_protection = title_security.protect_pending()

        from ..services.day_maintenance import (
            day_maintenance_service,
        )

        day_maintenance = (
            day_maintenance_service.process_pending()
        )
        if day_maintenance["failed"]:
            raise RuntimeError(
                "queued day maintenance is incomplete"
            )
    except WrongPasswordError as exc:
        raise HTTPException(
            status_code=401,
            detail="Incorrect vault password.",
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail="Invalid vault request.",
        ) from exc
    except Exception as exc:  # pragma: no cover
        logger.error(
            "vault operation failed: %s",
            type(exc).__name__,
        )
        vault.lock()
        raise HTTPException(
            status_code=500,
            detail="The vault operation failed.",
        ) from exc
    status = vault.status()
    return {
        "unlocked": True,
        "created": created,
        "title_protection": title_protection,
        "day_maintenance": day_maintenance,
        "initialised": bool(status["initialised"]),
        "required": bool(status["required"]),
        "cipher": str(status["cipher"]),
        "kdf": str(status["kdf"]),
        "iterations": int(status["iterations"]),
    }


@router.post("/lock")
async def lock() -> dict:
    """Drop the derived key from memory."""
    vault.lock()
    return {"unlocked": False, "locked": True}


@router.post("/unlock/change")
async def change_password(payload: ChangePasswordRequest) -> dict:
    """Password rotation is disabled until transactional re-encryption exists."""
    raise HTTPException(
        status_code=501,
        detail=(
            "Password rotation is temporarily unavailable because "
            "existing encrypted memories require transactional "
            "re-encryption and blind-index rebuilding."
        ),
    )

@router.get("/settings")
async def get_settings() -> dict:
    """Effective runtime settings (env defaults + persisted overrides)."""
    persisted = db.all_settings()
    return {
        "effective": {key: getattr(settings, key) for key in TUNABLE},
        "persisted": persisted,
        "env_only": {
            "host": settings.host,
            "port": settings.port,
            "ollama_host": settings.ollama_host,
            "chat_model": settings.chat_model,
            "embed_model": settings.embed_model,
            "embed_dim": settings.embed_dim,
            "stt_model": settings.stt_model,
            "offline_demo_mode": settings.offline_demo_mode,
            "vault_required": settings.vault_required,
            "pbkdf2_iterations": settings.pbkdf2_iterations,
        },
        "vector_dim": store.dim,
    }


@router.put("/settings")
async def update_settings(payload: SettingsPatch) -> dict:
    """Persist runtime overrides for the tunable keys above."""
    applied: dict[str, object] = {}
    rejected: dict[str, str] = {}
    for key, value in (payload.values or {}).items():
        if key not in TUNABLE:
            rejected[key] = "not runtime-tunable (set it via environment)"
            continue
        try:
            cast = TUNABLE[key]
            coerced = cast(value) if cast is not bool else _to_bool(value)
        except (TypeError, ValueError) as exc:
            rejected[key] = f"bad value: {exc}"
            continue
        setattr(settings, key, coerced)
        db.set_setting(key, coerced)
        applied[key] = coerced
    if rejected and not applied:
        raise HTTPException(status_code=400, detail={"rejected": rejected})

    # Keep the running capture service in sync with the persisted switch. The
    # old behaviour changed only ``settings.capture_enabled`` and required a
    # separate /api/capture/start or /stop call.
    if "capture_enabled" in applied:
        from ..capture.service import capture_service

        if bool(applied["capture_enabled"]):
            await capture_service.start()
        else:
            await capture_service.stop()

    db.log_event("settings_updated", str(applied))
    return {"applied": applied, "rejected": rejected}


def _to_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")
