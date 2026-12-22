"""Select and adapt EchoMem's Lite, Balanced and Performance profiles."""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any

from .events import bus
from .profiles import HardwareProfile, PROFILES, ProfileConfig, RuntimeState, conservative, protected
from .system_info import SystemInfo, snapshot

logger = logging.getLogger("echomem.profile")


@dataclass
class ProfileDecision:
    configured_mode: str
    recommended: HardwareProfile
    effective: HardwareProfile
    state: RuntimeState
    reason: str
    system: SystemInfo


class ProfileManager:
    def __init__(self) -> None:
        self._configured = "auto"
        self._recommended = HardwareProfile.LITE
        self._effective = HardwareProfile.LITE
        self._state = RuntimeState.NORMAL
        self._reason = "not initialized"
        self._system = snapshot()
        self._task: asyncio.Task | None = None
        self._elevated_since: float | None = None
        self._normal_since: float | None = None

    def initialise(self, configured: str = "auto") -> ProfileDecision:
        self._configured = configured.lower().strip()
        self._system = snapshot()
        mb = self._system.total_ram_mb
        if mb and mb < 5120:
            self._recommended = HardwareProfile.LITE
        elif mb and mb < 7168:
            self._recommended = HardwareProfile.BALANCED
        elif mb:
            self._recommended = HardwareProfile.PERFORMANCE
        else:
            self._recommended = HardwareProfile.LITE
        try:
            self._effective = self._recommended if self._configured == "auto" else HardwareProfile(self._configured)
        except ValueError:
            self._configured = "auto"
            self._effective = self._recommended
        # Native available-memory semantics are normalized by system_info.
        # Platform is a starting signal; measured pressure is authoritative.
        if self._system.memory_pressure == "critical":
            self._state = RuntimeState.PROTECTED
        elif self._system.memory_pressure == "elevated":
            self._state = RuntimeState.CONSERVATIVE
        else:
            self._state = RuntimeState.NORMAL
        self._reason = (
            f"{mb or 'unknown'} MB RAM; {self._system.platform_key}; "
            f"memory pressure {self._system.memory_pressure}"
        )
        return self.decision()

    @property
    def config(self) -> ProfileConfig:
        base = PROFILES[self._effective]
        if self._state == RuntimeState.PROTECTED:
            return protected(base)
        if self._state == RuntimeState.CONSERVATIVE:
            return conservative(base)
        return base

    @property
    def state(self) -> RuntimeState:
        return self._state

    def allows_background_vlm(self) -> bool:
        return self.config.vlm_background and self._state != RuntimeState.PROTECTED

    def decision(self) -> ProfileDecision:
        return ProfileDecision(self._configured, self._recommended, self._effective, self._state, self._reason, self._system)

    def describe(self) -> dict[str, Any]:
        d = self.decision()
        return {
            "configured_mode": d.configured_mode,
            "recommended_profile": d.recommended.value,
            "effective_profile": d.effective.value,
            "runtime_state": d.state.value,
            "reason": d.reason,
            "system": d.system.to_dict(),
            "effective_settings": self.config.to_dict(),
        }

    async def set_mode(self, mode: str) -> dict[str, Any]:
        self.initialise(mode)
        await self._publish()
        return self.describe()

    async def start_monitor(self, interval: float = 5.0) -> None:
        if self._task and not self._task.done():
            return
        self._task = asyncio.create_task(self._monitor(interval), name="echomem-resource-monitor")

    async def stop_monitor(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _monitor(self, interval: float) -> None:
        while True:
            await asyncio.sleep(max(2.0, interval))
            info = snapshot()
            self._system = info
            now = time.monotonic()
            desired = self._state
            from .config import settings
            below_reserve = info.available_ram_mb < PROFILES[self._effective].memory_reserve_mb
            if (info.memory_pressure == "critical" or below_reserve) and settings.allow_profile_auto_downgrade:
                desired = RuntimeState.PROTECTED
                self._elevated_since = self._elevated_since or now
                self._normal_since = None
            elif info.memory_pressure == "elevated" and settings.allow_profile_auto_downgrade:
                self._elevated_since = self._elevated_since or now
                self._normal_since = None
                if now - self._elevated_since >= 20:
                    desired = RuntimeState.CONSERVATIVE
            else:
                self._elevated_since = None
                self._normal_since = self._normal_since or now
                if now - self._normal_since >= 180:
                    desired = RuntimeState.NORMAL
            if desired != self._state:
                self._state = desired
                self._reason = (
                    f"available RAM {info.available_ram_mb} MB; pressure {info.memory_pressure}; "
                    f"profile reserve {PROFILES[self._effective].memory_reserve_mb} MB"
                )
                logger.warning("runtime state changed to %s: %s", desired.value, self._reason)
                await self._publish()
                if desired == RuntimeState.PROTECTED:
                    try:
                        from ..models.registry import registry
                        await registry.relieve_active_pressure()
                    except Exception as exc:
                        logger.debug("model unload during protection failed: %s", exc)

    async def _publish(self) -> None:
        await bus.publish({"type": "profile_status", **self.describe()})


profile_manager = ProfileManager()


