"""Lazy import shim for PortAudio bindings.

``sounddevice`` pulls in the PortAudio shared library, which is not present in
every environment (CI containers, headless servers). Importing it lazily keeps
``import backend.main`` cheap and lets :mod:`backend.audio.mic` degrade to
"unavailable" instead of exploding at start-up.
"""

from __future__ import annotations

from typing import Any

try:  # pragma: no cover - environment dependent
    import sounddevice as _sd

    sd: Any = _sd
except Exception:  # pragma: no cover - environment dependent
    sd = None  # type: ignore[assignment]

__all__ = ["sd"]


