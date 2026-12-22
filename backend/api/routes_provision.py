"""First-run model provisioning plan and status endpoints."""
from __future__ import annotations

import logging

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..services.provisioning import provisioning_service

logger = logging.getLogger("echomem.api.provision")

router = APIRouter(prefix="/api/provision", tags=["provisioning"])


class PlanRequest(BaseModel):
    profile: Literal["auto", "lite", "balanced", "performance"] = "auto"


@router.get("/status")
async def status() -> dict:
    return provisioning_service.status()


@router.post("/plan")
async def plan(payload: PlanRequest | None = None) -> dict:
    try:
        return await provisioning_service.plan((payload or PlanRequest()).profile)
    except (ValueError, RuntimeError) as exc:
        logger.warning(
            "provisioning request rejected: %s",
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=422,
            detail="The provisioning request is invalid.",
        ) from exc
