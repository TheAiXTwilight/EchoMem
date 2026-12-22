"""Hardware-aware provisioning planner. This milestone plans; it does not download."""
from __future__ import annotations

import shutil
from importlib.util import find_spec
from pathlib import Path
from typing import Any

from ..core.profiles import HardwareProfile
from ..core.system_info import snapshot
from ..models.ollama import ollama
from ..provisioning.manifest import Manifest, load_manifest
from ..provisioning.state import read_state


class ProvisioningService:
    def recommend(self, total_ram_mb: int) -> HardwareProfile:
        if not total_ram_mb or total_ram_mb < 5120:
            return HardwareProfile.LITE
        if total_ram_mb < 7168:
            return HardwareProfile.BALANCED
        return HardwareProfile.PERFORMANCE

    async def plan(self, requested: str = "auto") -> dict[str, Any]:
        manifest = load_manifest()
        system = snapshot()
        recommended = self.recommend(system.total_ram_mb)
        selected = recommended if requested == "auto" else HardwareProfile(requested)
        installed_ollama: set[str] = set()
        try:
            tags = await ollama.tags()
            installed_ollama = {
                str(row.get("name") or row.get("model") or "") for row in tags
            }
        except Exception:
            pass

        components: list[dict[str, Any]] = []
        warnings: list[str] = []
        download_bytes = installed_bytes = 0
        for component_id in manifest.profiles[selected.value]:
            artifact = manifest.artifacts[component_id]
            installed = self._installed(artifact, installed_ollama)
            ready = self._automatable(artifact)
            size = int(artifact.get("download_bytes", 0) or 0)
            installed_size = int(artifact.get("installed_bytes", size) or size)
            if not installed:
                download_bytes += size
                installed_bytes += installed_size
            if not ready:
                warnings.append(
                    f"{component_id} has no verified URL/checksum yet; automatic installation is blocked"
                )
            components.append({
                "id": component_id,
                "kind": artifact["kind"],
                "installed": installed,
                "automatic_install_ready": ready,
                "download_bytes": 0 if installed else size,
                "license": artifact.get("license", "unknown"),
            })

        free = shutil.disk_usage(Path.home()).free
        required_with_margin = int(installed_bytes * 1.25) + 250_000_000
        if free < required_with_margin:
            warnings.append("insufficient free disk space for selected profile plus safety margin")
        if system.memory_pressure != "normal":
            warnings.append(
                f"current memory pressure is {system.memory_pressure}; calibration may select conservative operation"
            )
        return {
            "manifest_version": manifest.version,
            "requested_mode": requested,
            "recommended_profile": recommended.value,
            "selected_profile": selected.value,
            "hardware": system.to_dict(),
            "components": components,
            "missing_components": [row["id"] for row in components if not row["installed"]],
            "estimated_download_bytes": download_bytes,
            "estimated_installed_bytes": installed_bytes,
            "free_disk_bytes": free,
            "required_disk_with_margin_bytes": required_with_margin,
            "can_start_automatically": not warnings and free >= required_with_margin,
            "warnings": warnings,
        }

    def status(self) -> dict[str, Any]:
        try:
            manifest = load_manifest()
            manifest_info = {"valid": True, "version": manifest.version}
        except Exception as exc:
            manifest_info = {"valid": False, "error": str(exc)}
        return {"manifest": manifest_info, "state": read_state()}

    def _installed(self, artifact: dict[str, Any], ollama_models: set[str]) -> bool:
        kind = artifact["kind"]
        if kind == "ollama":
            model = str(artifact.get("model", ""))
            return model in ollama_models or f"{model}:latest" in ollama_models
        if kind == "python-package":
            package = str(artifact.get("package", "")).replace("-", "_")
            return bool(package and find_spec(package))
        if kind == "faster-whisper-cache":
            model = str(artifact.get("model", "")).replace(".", "-")
            cache = Path.home() / ".cache" / "huggingface" / "hub"
            return any(cache.glob(f"models--Systran--faster-whisper-{model}*"))
        files = artifact.get("files", [])
        root = Path(__file__).resolve().parents[2]
        return bool(files) and all((root / str(row["destination"])).is_file() for row in files)

    def _automatable(self, artifact: dict[str, Any]) -> bool:
        if artifact["kind"] in {"ollama", "python-package", "faster-whisper-cache"}:
            return True
        files = artifact.get("files", [])
        return bool(files) and all(row.get("url") and row.get("sha256") for row in files)


provisioning_service = ProvisioningService()
