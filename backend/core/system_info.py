"""Cross-platform resource detection without loading AI models."""
from __future__ import annotations

import os
import platform
from dataclasses import asdict, dataclass
from typing import Any

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None


@dataclass(frozen=True)
class SystemInfo:
    os: str
    os_version: str
    architecture: str
    total_ram_mb: int
    available_ram_mb: int
    used_percent: float
    swap_used_mb: int
    cpu_cores: int
    acceleration: str
    memory_pressure: str

    @property
    def platform_key(self) -> str:
        return f"{self.os}-{self.architecture}-{self.acceleration}"

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "platform_key": self.platform_key}


def _acceleration(os_name: str, arch: str) -> str:
    if os_name == "macos" and arch == "arm64":
        return "metal"
    # Do not claim CUDA/DirectML merely because a display adapter exists.
    return "cpu"


def snapshot() -> SystemInfo:
    os_name = {"Darwin": "macos", "Windows": "windows", "Linux": "linux"}.get(
        platform.system(), platform.system().lower()
    )
    arch_raw = platform.machine().lower()
    arch = "arm64" if arch_raw in {"arm64", "aarch64"} else "x64" if arch_raw in {"amd64", "x86_64"} else arch_raw
    if psutil:
        vm = psutil.virtual_memory()
        sw = psutil.swap_memory()
        total = int(vm.total / 1024**2)
        available = int(vm.available / 1024**2)
        percent = float(vm.percent)
        swap = int(sw.used / 1024**2)
        cores = psutil.cpu_count(logical=False) or psutil.cpu_count() or 1
    else:  # conservative fallback
        total = available = swap = 0
        percent = 100.0
        cores = os.cpu_count() or 1
    ratio = available / total if total else 0.0
    pressure = "critical" if ratio < 0.10 or percent >= 92 else "elevated" if ratio < 0.20 or percent >= 82 else "normal"
    return SystemInfo(
        os=os_name,
        os_version=platform.release(),
        architecture=arch,
        total_ram_mb=total,
        available_ram_mb=available,
        used_percent=percent,
        swap_used_mb=swap,
        cpu_cores=int(cores),
        acceleration=_acceleration(os_name, arch),
        memory_pressure=pressure,
    )
