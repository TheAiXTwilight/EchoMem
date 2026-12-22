"""Atomic, non-secret provisioning state persistence."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from ..core.config import settings


def state_path() -> Path:
    return settings.data_dir / "provisioning" / "state.json"


def read_state() -> dict[str, Any]:
    path = state_path()
    if not path.exists():
        return {"status": "not_started", "completed": [], "failed": []}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {"status": "invalid"}
    except (OSError, ValueError):
        return {"status": "invalid", "completed": [], "failed": []}


def write_state(value: dict[str, Any]) -> None:
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {**value, "updated_at": time.time()}
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(temporary, path)
