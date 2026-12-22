"""Pydantic request/response models for the EchoMem HTTP API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


# --------------------------------------------------------------------- vault
class UnlockRequest(BaseModel):
    password: str = Field(min_length=1, description="Master password")


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1)
    new_password: str = Field(min_length=8)


class VaultStatus(BaseModel):
    initialised: bool
    unlocked: bool
    required: bool
    cipher: str
    kdf: str
    iterations: int


# ------------------------------------------------------------------ assistant
class WakeRequest(BaseModel):
    reason: str | None = None


class SayRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    speak: bool = True


class TextQueryRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


# ----------------------------------------------------------------------- chat
class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    top_k: int = Field(default=6, ge=1, le=50)
    history: list[dict[str, str]] = Field(default_factory=list)
    speak: bool = False
    stream: bool = False


class ChatResponse(BaseModel):
    answer: str
    question: str
    sources: list[dict[str, Any]] = Field(default_factory=list)
    engine: str | None = None
    mode: str | None = None
    latency_ms: int = 0
    spoken: bool = False


class QueryRequest(BaseModel):
    query: str = Field(min_length=1, max_length=4000)
    top_k: int = Field(default=6, ge=1, le=50)
    app: str | None = None
    day: str | None = None


# --------------------------------------------------------------------- memory
class MemorySearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=4000)
    top_k: int = Field(default=6, ge=1, le=50)


class MemoryHit(BaseModel):
    score: float
    ts: float
    time_human: str
    day: str = ""
    app: str = ""
    title: str = ""
    caption: str = ""

# -------------------------------------------------------------------- capture
class CaptureControl(BaseModel):
    paused: bool | None = None


class FrameIngestResponse(BaseModel):
    """Operational ingestion status without captured content or internals."""

    stored: bool
    dropped: bool
    reason: str | None = None
    app: str = ""
    encrypted: bool = False
    embed_mode: str | None = None
    vector_dim: int | None = None
    entity_indexed: bool = False
    episode_updated: bool = False
    episode_count: int = 0
    latency_ms: int = 0

class TTSRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    voice: str | None = None
    speed: float = Field(default=1.0, ge=0.5, le=2.0)
    play: bool = False


class TTSResponse(BaseModel):
    engine: str
    voice: str
    sample_rate: int
    duration_s: float
    url: str
    played: bool = False


# ------------------------------------------------------------------- settings
class SettingsPatch(BaseModel):
    values: dict[str, Any]


class StatusEnvelope(BaseModel):
    ok: Literal[True] = True
    service: str = "echomem-backend"
    version: str = "1.0.0"


