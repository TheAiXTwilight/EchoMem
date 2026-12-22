"""Validated model manifest used by planning and installation."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..core.config import settings


class ManifestError(RuntimeError):
    pass


@dataclass(frozen=True)
class Manifest:
    schema_version: int
    version: str
    profiles: dict[str, list[str]]
    artifacts: dict[str, dict[str, Any]]


def manifest_path() -> Path:
    return settings.models_dir / "manifest.json"


def load_manifest(path: Path | None = None) -> Manifest:
    source = path or manifest_path()
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ManifestError(f"cannot read model manifest {source}: {exc}") from exc
    if raw.get("schema_version") != 1:
        raise ManifestError("unsupported model manifest schema")
    artifacts = raw.get("artifacts")
    profile_rows = raw.get("profiles")
    if not isinstance(artifacts, dict) or not isinstance(profile_rows, dict):
        raise ManifestError("manifest requires profiles and artifacts objects")
    profiles: dict[str, list[str]] = {}
    for name in ("lite", "balanced", "performance"):
        row = profile_rows.get(name)
        components = row.get("components") if isinstance(row, dict) else None
        if not isinstance(components, list) or not components:
            raise ManifestError(f"profile {name!r} has no component list")
        missing = [item for item in components if item not in artifacts]
        if missing:
            raise ManifestError(f"profile {name!r} references unknown artifacts: {missing}")
        profiles[name] = [str(item) for item in components]
    for artifact_id, artifact in artifacts.items():
        if not isinstance(artifact, dict) or not artifact.get("kind"):
            raise ManifestError(f"invalid artifact {artifact_id!r}")
        for file in artifact.get("files", []):
            destination = Path(str(file.get("destination", "")))
            if not destination.parts or destination.is_absolute() or ".." in destination.parts:
                raise ManifestError(f"unsafe destination in {artifact_id!r}")
    return Manifest(1, str(raw.get("manifest_version", "unknown")), profiles, artifacts)
