"""Resource profiles for EchoMem's supported 4/6/8 GB computers."""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from enum import Enum
from typing import Any


class HardwareProfile(str, Enum):
    LITE = "lite"
    BALANCED = "balanced"
    PERFORMANCE = "performance"


class RuntimeState(str, Enum):
    NORMAL = "normal"
    CONSERVATIVE = "conservative"
    PROTECTED = "protected"


@dataclass(frozen=True)
class ProfileConfig:
    name: HardwareProfile
    vlm_model: str
    vlm_background: bool
    vlm_on_demand: bool
    answer_mode: str
    ingestion_mode: str
    llm_num_ctx: int
    llm_keep_alive: str
    capture_interval_s: float
    capture_max_width: int
    capture_jpeg_quality: int
    capture_queue_size: int
    stt_model: str
    tts_engine: str
    max_answer_chars: int
    memory_reserve_mb: int

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["name"] = self.name.value
        return out


# Models chosen for CPU-first, local operation. 0.8B is deliberately restricted
# to Lite/on-demand work; 2B is the quality floor for background visual memory.
PROFILES: dict[HardwareProfile, ProfileConfig] = {
    HardwareProfile.LITE: ProfileConfig(
        name=HardwareProfile.LITE,
        vlm_model="qwen3.5:0.8b",
        vlm_background=False,
        vlm_on_demand=True,
        answer_mode="extractive",
        ingestion_mode="ocr_first",
        llm_num_ctx=2048,
        llm_keep_alive="0",
        capture_interval_s=12.0,
        capture_max_width=960,
        capture_jpeg_quality=62,
        capture_queue_size=1,
        stt_model="tiny.en",
        tts_engine="piper",
        max_answer_chars=500,
        memory_reserve_mb=700,
    ),
    HardwareProfile.BALANCED: ProfileConfig(
        name=HardwareProfile.BALANCED,
        vlm_model="qwen3.5:2b-q4_K_M",
        vlm_background=True,
        vlm_on_demand=True,
        answer_mode="generative_grounded",
        ingestion_mode="ocr_then_vlm",
        llm_num_ctx=3072,
        llm_keep_alive="30s",
        capture_interval_s=7.0,
        capture_max_width=1024,
        capture_jpeg_quality=68,
        capture_queue_size=1,
        stt_model="base.en",
        tts_engine="piper",
        max_answer_chars=800,
        memory_reserve_mb=900,
    ),
    HardwareProfile.PERFORMANCE: ProfileConfig(
        name=HardwareProfile.PERFORMANCE,
        vlm_model="qwen3.5:2b-q4_K_M",
        vlm_background=True,
        vlm_on_demand=True,
        answer_mode="generative_grounded",
        ingestion_mode="ocr_then_vlm",
        llm_num_ctx=2048,
        # Release Qwen immediately after each request so Kokoro can use the
        # same unified-memory pool on supported 8 GB systems.
        llm_keep_alive="0",
        capture_interval_s=4.0,
        capture_max_width=1280,
        capture_jpeg_quality=72,
        capture_queue_size=2,
        stt_model="base.en",
        tts_engine="kokoro",
        max_answer_chars=1200,
        memory_reserve_mb=1100,
    ),
}


def conservative(config: ProfileConfig) -> ProfileConfig:
    return replace(
        config,
        llm_num_ctx=min(config.llm_num_ctx, 2048),
        llm_keep_alive="0",
        capture_interval_s=max(config.capture_interval_s, 10.0),
        capture_max_width=min(config.capture_max_width, 960),
        capture_queue_size=1,
    )


def protected(config: ProfileConfig) -> ProfileConfig:
    return replace(
        conservative(config),
        vlm_background=False,
        ingestion_mode="ocr_first",
        answer_mode="extractive",
        tts_engine="disabled",
    )
