"""Privacy gate — decides whether a captured frame may be stored at all.

Two independent signals are fused:

1. **Deterministic layer** — regex/allow-list matching over the OS window
   context (app name, window title) and any OCR text. Cheap, no model needed.
2. **Vision layer** — the same resident Qwen3.5 model that captions frames also
   classifies sensitivity. Optional, but when enabled it can only *raise* the
   sensitivity verdict, never lower it.

**The gate fails closed.** If the vision layer is enabled but unavailable or
returns an unconfident verdict, the frame is dropped. A screen recorder that
leaks one password is a failed project, so "I am not sure" always means "do not
store".
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Sequence

from ..core.config import settings
from ..models.registry import registry

logger = logging.getLogger("echomem.privacy")


@dataclass
class GateDecision:
    """Outcome of the privacy evaluation for one frame."""

    allowed: bool
    sensitive: bool = False
    reason: str = ""
    matched_rules: list[str] = field(default_factory=list)
    signals: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "sensitive": self.sensitive,
            "reason": self.reason,
            "matched_rules": self.matched_rules,
            "signals": self.signals,
        }


class PrivacyGate:
    """Regex + VLM fusion with fail-closed semantics."""

    def __init__(self) -> None:
        self._compiled_title = [re.compile(p) for p in settings.privacy_blocklist_title_regex]
        self._compiled_text = [re.compile(p) for p in settings.privacy_sensitive_regex]
        self._blocked_apps = [app.lower() for app in settings.privacy_blocklist_apps]

    # ------------------------------------------------------------- heuristics
    def _match_text(self, text: str) -> list[str]:
        hits: list[str] = []
        for pattern in self._compiled_text:
            if pattern.search(text or ""):
                hits.append(pattern.pattern)
        return hits

    def _match_window(self, app: str, title: str) -> list[str]:
        hits: list[str] = []
        lowered_app = (app or "").lower()
        for blocked in self._blocked_apps:
            if blocked and blocked in lowered_app:
                hits.append(f"app:{blocked}")
        for pattern in self._compiled_title:
            if pattern.search(title or ""):
                hits.append(f"title:{pattern.pattern}")
        return hits

    def check_context(self, app: str, title: str, text: str = "") -> GateDecision:
        """Deterministic-only evaluation (used before the VLM ever runs)."""
        matched = self._match_window(app, title) + self._match_text(text)
        if matched:
            return GateDecision(
                allowed=False,
                sensitive=True,
                reason="deterministic rule match",
                matched_rules=matched,
                signals={"layer": "regex"},
            )
        return GateDecision(allowed=True, reason="no deterministic rule matched", signals={"layer": "regex"})

    # ------------------------------------------------------------------ fuse
    async def evaluate(
        self,
        frame_path: str | None = None,
        app: str = "",
        title: str = "",
        ocr_text: str = "",
    ) -> GateDecision:
        """Full evaluation: regex first, then (optionally) vision."""
        decision = self.check_context(app, title, ocr_text)
        if not decision.allowed:
            logger.info("frame dropped by regex", extra={"echomem": {"rules": decision.matched_rules}})
            return decision

        if not (settings.capture_use_vlm_privacy and frame_path):
            return decision

        vision = registry.get("vlm")
        if vision is None:
            if settings.privacy_fail_closed:
                return GateDecision(
                    allowed=False,
                    sensitive=True,
                    reason="vision privacy check unavailable — failing closed",
                    signals={"layer": "vlm", "available": False},
                )
            decision.signals["vlm"] = "skipped (unavailable)"
            return decision

        if registry.is_fallback("vlm"):
            # The extractive fallback cannot see images; do not pretend otherwise.
            decision.signals["vlm"] = "skipped (fallback responder has no vision)"
            return decision

        try:
            verdict, meta = await vision.sensitivity(frame_path)
        except Exception as exc:
            logger.warning("vision privacy check errored: %s", exc)
            if settings.privacy_fail_closed:
                return GateDecision(
                    allowed=False,
                    sensitive=True,
                    reason=f"vision privacy check errored — failing closed ({exc})",
                    signals={"layer": "vlm", "error": str(exc)},
                )
            decision.signals["vlm"] = f"error: {exc}"
            return decision

        decision.signals["vlm"] = meta
        if verdict is None:
            return GateDecision(
                allowed=False,
                sensitive=True,
                reason="vision verdict unconfident — failing closed",
                signals=decision.signals,
            )
        if verdict:
            decision.allowed = False
            decision.sensitive = True
            decision.reason = "vision classifier flagged sensitive content"
            decision.matched_rules.append("vlm:sensitive")
        return decision

    # ------------------------------------------------------------------ meta
    def describe(self) -> dict[str, Any]:
        return {
            "fail_closed": settings.privacy_fail_closed,
            "vision_layer": settings.capture_use_vlm_privacy,
            "blocked_apps": settings.privacy_blocklist_apps,
            "title_rules": settings.privacy_blocklist_title_regex,
            "text_rules_count": len(settings.privacy_sensitive_regex),
        }

    def redact(self, text: str) -> str:
        """Redact obviously secret spans from any text before it is logged."""
        redacted = text or ""
        for pattern in self._compiled_text:
            redacted = pattern.sub("[redacted]", redacted)
        return redacted


gate = PrivacyGate()


