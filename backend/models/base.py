"""Shared model plumbing: availability probing and graceful degradation.

Every engine in ``models/`` follows the same contract:

    class SomeEngine:
        name = "engine-id"
        def available(self) -> tuple[bool, str]:   # real probe, no guessing
        def describe(self) -> dict                 # for /api/models/status

Import of heavy/optional third-party packages is *lazy* (inside the engine) so
the FastAPI process starts instantly and degrades cleanly when a model is not
installed on the machine.
"""

from __future__ import annotations

import asyncio
import importlib
import logging
import time
from typing import Any, Callable, Coroutine

logger = logging.getLogger("echomem.models")


class EngineUnavailable(RuntimeError):
    """Raised when an engine is required but not usable on this machine."""

    def __init__(self, engine: str, reason: str, hint: str | None = None) -> None:
        self.engine = engine
        self.reason = reason
        self.hint = hint
        super().__init__(f"{engine} unavailable: {reason}" + (f" ({hint})" if hint else ""))


def have(module: str) -> bool:
    """Return True if a python module is importable."""
    try:
        importlib.import_module(module)
        return True
    except Exception:
        return False


def lazy(module: str, pip_name: str | None = None):
    """Import a module, raising a helpful EngineUnavailable on failure."""
    try:
        return importlib.import_module(module)
    except Exception as exc:  # pragma: no cover - environment dependent
        raise EngineUnavailable(
            module,
            f"python package not importable: {exc}",
            hint=f"pip install {pip_name or module}",
        ) from exc


def run_blocking(func: Callable[..., Any], *args: Any, executor: Any = None, **kwargs: Any) -> Coroutine:
    """Run a blocking callable in the default executor (never block the loop)."""
    loop = asyncio.get_running_loop()
    return loop.run_in_executor(executor, lambda: func(*args, **kwargs))


class Timer:
    """Context manager returning elapsed milliseconds."""

    def __init__(self) -> None:
        self.ms = 0

    def __enter__(self) -> "Timer":
        self._start = time.perf_counter()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.ms = int((time.perf_counter() - self._start) * 1000)


