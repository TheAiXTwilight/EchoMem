"""EchoMem backend configuration.

Every value is overridable through environment variables prefixed with
``ECHOMEM_`` (e.g. ``ECHOMEM_PORT=9000``) or through a ``.env`` file placed
next to ``backend/`` or in the repo root.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import List

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _default_data_dir() -> Path:
    """Repository root is the parent of ``backend/``."""
    return Path(__file__).resolve().parents[2] / "data"


class Settings(BaseSettings):
    """Typed runtime configuration for the EchoMem backend."""

    model_config = SettingsConfigDict(
        env_prefix="ECHOMEM_",
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ---------------------------------------------------------------- server
    host: str = Field(default="127.0.0.1", description="Bind address. v1 is localhost-only.")
    port: int = Field(default=8000, ge=1, le=65535)
    reload: bool = False
    log_level: str = "INFO"
    log_json: bool = False
    cors_origins: List[str] = Field(
        default_factory=lambda: [
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            "http://[::1]:5173",
            "tauri://localhost",
            "http://tauri.localhost",
        ]
    )

    # ----------------------------------------------------------------- paths
    data_dir: Path = Field(default_factory=_default_data_dir)
    models_dir: Path = Field(default_factory=lambda: Path(__file__).resolve().parents[2] / "models")

    @field_validator("data_dir", "models_dir", mode="before")
    @classmethod
    def _expand(cls, value: object) -> object:
        if isinstance(value, str):
            return Path(os.path.expanduser(value))
        return value

    @field_validator("tts_model_path", "tts_voices_path", "piper_model_path", "wakeword_model_path")
    @classmethod
    def _resolve_model_path(cls, value: str) -> str:
        """Make relative model paths work from any working directory.

        The quick-start says ``cd backend && uvicorn main:app``, but the model
        paths are written relative to the *repo root*. Without this, a teammate
        who launches from ``backend/`` silently loses TTS and the wake word
        because ``models/...`` does not resolve. Try the CWD first, then fall
        back to the repo root.
        """
        path = Path(os.path.expanduser(str(value)))
        if path.is_absolute() or path.exists():
            return str(path)
        repo_root = Path(__file__).resolve().parents[2] / path
        return str(repo_root if repo_root.exists() else path)

    @property
    def db_dir(self) -> Path:
        return self.data_dir / "db"

    @property
    def frames_dir(self) -> Path:
        return self.data_dir / "frames"

    @property
    def audio_dir(self) -> Path:
        return self.data_dir / "audio"

    # ------------------------------------------------------------- ollama/vlm
    ollama_host: str = "http://127.0.0.1:11434"
    chat_model: str = "qwen3.5:2b"
    vision_model: str = "qwen3.5:2b"
    embed_model: str = "nomic-embed-text:v1.5"
    embed_dim: int = 768
    # These are safe base defaults. In auto mode the effective values come from
    # profile_manager (Lite 4 GB / Balanced 6 GB / Performance 8 GB).
    hardware_profile: str = Field(default="auto", pattern="^(auto|lite|balanced|performance)$")
    allow_profile_auto_downgrade: bool = True
    allow_profile_auto_upgrade: bool = False
    run_first_start_calibration: bool = True
    memory_monitor_enabled: bool = True
    memory_monitor_interval_s: float = 5.0
    llm_num_ctx: int = Field(default=2048, ge=512, le=8192)
    llm_temperature: float = 0.2
    llm_timeout_s: float = 180.0
    llm_keep_alive: str = "0"
    embed_keep_alive: str = "0"
    embed_num_ctx: int = 8192

    # -------------------------------------------------------------------- stt
    stt_model: str = "base.en"
    stt_device: str = "cpu"
    stt_compute_type: str = "int8"
    stt_language: str = "en"

    # -------------------------------------------------------------------- tts
    tts_voice: str = "af_heart"
    tts_speed: float = 1.0
    tts_sample_rate: int = 24000
    tts_enabled: bool = True
    tts_model_path: str = "models/kokoro/kokoro-v1.0.onnx"
    tts_voices_path: str = "models/kokoro/voices-v1.0.bin"
    piper_executable: str = "piper"
    piper_model_path: str = "models/piper/en_US-lessac-medium.onnx"

    # --------------------------------------------------------------- wake word
    wakeword_enabled: bool = True
    wakeword_model_path: str = "models/wakeword/hey_echo.onnx"
    wakeword_threshold: float = 0.5
    wakeword_debounce_s: float = 2.0

    # ------------------------------------------------------------------ audio
    mic_device: str | None = None
    mic_sample_rate: int = 16000
    mic_channels: int = 1
    vad_start_threshold: float = 0.020
    vad_end_threshold: float = 0.015
    vad_silence_s: float = 0.7
    max_utterance_s: float = 7.0
    listen_timeout_s: float = 12.0
    # Safe barge-in remains disabled until runtime AEC integration and
    # interruption regressions pass on supported physical devices.
    barge_in_enabled: bool = False
    barge_in_filter_length: int = 512
    barge_in_calibration_attempts: int = 2

    # ---------------------------------------------------------------- capture
    capture_enabled: bool = True
    capture_interval_s: float = 2.5
    capture_monitor: int = 0
    capture_phash_size: int = 32
    capture_phash_distance: int = 8
    capture_store_frames: bool = True
    capture_jpeg_quality: int = 72
    capture_max_width: int = 1280
    capture_use_vlm_privacy: bool = True

    # ---------------------------------------------------------------- privacy
    privacy_blocklist_apps: List[str] = Field(
        default_factory=lambda: [
            "keepass",
            "keepassxc",
            "bitwarden",
            "1password",
            "lastpass",
            "dashlane",
            "passwordmanager",
            "privatesafari",
        ]
    )
    privacy_blocklist_title_regex: List[str] = Field(
        default_factory=lambda: [
            r"(?i)private\s*browsing",
            r"(?i)incognito",
            r"(?i)inprivate",
            r"(?i)\borg\s*\.?\s*chart\b",
        ]
    )
    privacy_sensitive_regex: List[str] = Field(
        default_factory=lambda: [
            r"(?i)\b(password|passwd|pwd)\b\s*[:=]",
            r"(?i)\b(otp|one[- ]?time[- ]?code|verification\s+code|2fa|mfa\s+code)\b",
            r"(?i)\b(cvv|cvc|security\s+code)\b",
            r"\b(?:\d[ -]?){13,19}\b",
            r"(?i)\b(routing\s+number|ifsc|sort\s+code|account\s+number)\b",
            r"(?i)\b(api[_-]?key|secret[_-]?key|access[_-]?token|bearer)\b\s*[:=]",
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
            r"(?i)\b(seed\s+phrase|recovery\s+phrase|mnemonic)\b",
            r"(?i)\b(netbanking|internet\s+banking|hdfc|icici|sbi\s*yono|paypal|upi\s*id)\b",
            r"(?i)\b(enter\s+your\s+pin|atm\s+pin|mpin)\b",
        ]
    )
    privacy_fail_closed: bool = True

    # ------------------------------------------------------------ encryption
    vault_required: bool = True
    pbkdf2_iterations: int = 100_000
    encrypt_frames_at_rest: bool = True
    encrypt_text_at_rest: bool = True

    # ------------------------------------------------------------- retrieval
    retrieval_top_k: int = 6
    retrieval_time_decay_days: float = 14.0
    retrieval_min_score: float = 0.0

    # ------------------------------------------------------- lifecycle / ui
    idle_return_to_sleep_s: float = 8.0
    speaking_ui_hide_s: float = 6.0
    conversation_session_s: float = Field(default=120.0, ge=15.0, le=600.0)
    conversation_resume_s: float = Field(default=86400.0, ge=120.0, le=604800.0)
    conversation_history_turns: int = Field(default=6, ge=1, le=20)
    max_answer_chars: int = 1200

    # ------------------------------------------------------------- behaviour
    offline_demo_mode: bool = Field(
        default=False,
        description=(
            "OFF by default. When true, missing local models are substituted by the "
            "clearly-labelled local fallback engines so the pipeline stays demonstrable "
            "on a machine without model weights. Every response then carries engine='fallback'."
        ),
    )

    def ensure_dirs(self) -> None:
        for path in (self.data_dir, self.db_dir, self.frames_dir, self.audio_dir, self.models_dir):
            path.mkdir(parents=True, exist_ok=True)


settings = Settings()


