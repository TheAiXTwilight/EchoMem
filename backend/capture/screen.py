"""Screen frame grabber and OS window context.

* Frame grab — ``mss`` (fast, cross-platform, no display server required on
  Windows/macOS). On a headless Linux box it fails cleanly and reports itself
  unavailable.
* Window context — the foreground application name and window title, which is
  what makes a memory answerable ("you were in VS Code on login.tsx"). Native
  Win32 APIs on Windows, AppleScript on macOS, xdotool/wmctrl on Linux.
"""

from __future__ import annotations

import logging
import platform
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..core.config import settings
from .phash import phash as compute_phash

logger = logging.getLogger("echomem.capture")


@dataclass
class Frame:
    """A captured screenshot plus its OS context."""

    path: Path
    image: Any
    phash: str
    app: str
    title: str
    width: int
    height: int

    def context_hint(self) -> str:
        parts = [part for part in (self.app, self.title) if part]
        return " — ".join(parts)


class ScreenCapture:
    """Grab frames from the primary (or configured) monitor."""

    name = "mss"

    def __init__(self, monitor_index: int | None = None) -> None:
        self.monitor_index = int(monitor_index if monitor_index is not None else settings.capture_monitor)
        self._sct: Any = None

    # --------------------------------------------------------------- probing
    def _load(self) -> Any:
        if self._sct is not None:
            return self._sct
        import mss  # lazy: heavy weight on Windows, absent on headless boxes

        # mss >= 10 renamed mss.mss() to mss.MSS(); the old name still works
        # but raises a DeprecationWarning and is scheduled for removal.
        factory = getattr(mss, "MSS", None) or getattr(mss, "mss")
        self._sct = factory()
        return self._sct

    def available(self) -> tuple[bool, str]:
        try:
            sct = self._load()
        except Exception as exc:
            return False, f"mss unavailable: {exc}"
        try:
            monitors = sct.monitors
        except Exception as exc:
            return False, f"no monitors: {exc}"
        if len(monitors) <= 1:
            return False, "no monitors detected (headless session?)"
        return True, f"{len(monitors) - 1} monitor(s) available"

    def describe(self) -> dict[str, Any]:
        ok, detail = self.available()
        monitors: list[dict[str, int]] = []
        if ok:
            try:
                monitors = [dict(m) for m in self._sct.monitors]
            except Exception:
                monitors = []
        return {
            "engine": self.name,
            "available": ok,
            "detail": detail,
            "monitor_index": self.monitor_index,
            "monitors": monitors,
            "platform": platform.system(),
        }

    # ----------------------------------------------------------------- grab
    def grab(self) -> Frame | None:
        """Capture one frame, downscale it, and return it with context."""
        from PIL import Image

        sct = self._load()
        index = min(self.monitor_index + 1, len(sct.monitors) - 1)
        raw = sct.grab(sct.monitors[index])
        image = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

        from ..core.profile_manager import profile_manager
        profile = profile_manager.config
        if image.width > profile.capture_max_width:
            ratio = profile.capture_max_width / float(image.width)
            image = image.resize(
                (profile.capture_max_width, int(image.height * ratio)), Image.Resampling.LANCZOS
            )

        app, title = window_context()
        settings.frames_dir.mkdir(parents=True, exist_ok=True)
        stamp = _now_stamp()
        path = settings.frames_dir / f"frame-{stamp}.jpg"
        image.save(path, "JPEG", quality=profile.capture_jpeg_quality, optimize=True)
        return Frame(
            path=path,
            image=image,
            phash=compute_phash(image),
            app=app,
            title=title,
            width=image.width,
            height=image.height,
        )

    def close(self) -> None:
        if self._sct is not None:
            try:
                self._sct.close()
            except Exception:
                pass
            self._sct = None


# ---------------------------------------------------------------------------
# Foreground window context
# ---------------------------------------------------------------------------

def window_context() -> tuple[str, str]:
    """Return ``(app_name, window_title)`` for the foreground window."""
    system = platform.system()
    try:
        if system == "Windows":
            return _windows_context()
        if system == "Darwin":
            return _macos_context()
        return _linux_context()
    except Exception as exc:  # pragma: no cover - platform specific
        logger.debug("window context unavailable: %s", exc)
        return ("", "")


def _windows_context() -> tuple[str, str]:  # pragma: no cover - Windows only
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    handle = user32.GetForegroundWindow()
    if not handle:
        return ("", "")
    length = user32.GetWindowTextLengthW(handle)
    buffer = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(handle, buffer, length + 1)
    title = buffer.value

    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(handle, ctypes.byref(pid))
    process = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    app = ""
    if process:
        try:
            exe = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if kernel32.QueryFullProcessImageNameW(process, 0, exe, ctypes.byref(size)):
                app = Path(exe.value).stem
        finally:
            kernel32.CloseHandle(process)
    return (app, title)


def _macos_context() -> tuple[str, str]:  # pragma: no cover - macOS only
    script = (
        'tell application "System Events" to set frontApp to '
        "name of first application process whose frontmost is true\n"
        'tell application "System Events" to tell (first application process whose frontmost is true) '
        "to set windowTitle to name of front window\n"
        'return frontApp & "\\n" & windowTitle'
    )
    output = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=3)
    lines = (output.stdout or "").strip().split("\n")
    app = lines[0].strip() if lines else ""
    title = lines[1].strip() if len(lines) > 1 else ""
    return (app, title)


def _linux_context() -> tuple[str, str]:  # pragma: no cover - Linux only
    title = ""
    if shutil.which("xdotool"):
        wid = subprocess.run(
            ["xdotool", "getactivewindow"], capture_output=True, text=True, timeout=3
        ).stdout.strip()
        if wid:
            title = subprocess.run(
                ["xdotool", "getwindowname", wid], capture_output=True, text=True, timeout=3
            ).stdout.strip()
    app = ""
    if shutil.which("xdotool") and title:
        pid = subprocess.run(
            ["xdotool", "getactivewindow", "getwindowpid"], capture_output=True, text=True, timeout=3
        ).stdout.strip()
        if pid.isdigit():
            try:
                app = Path(f"/proc/{pid}/exe").resolve().name
            except OSError:
                app = ""
    return (app, title)


def _now_stamp() -> str:
    from datetime import datetime

    return datetime.now().strftime("%Y%m%d-%H%M%S-%f")


screen = ScreenCapture()


