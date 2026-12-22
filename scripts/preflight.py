#!/usr/bin/env python3
"""EchoMem preflight — tells you, on YOUR machine, whether the stack will run.

    python scripts/preflight.py

Run this before anything else. It checks the things that differ per machine and
cannot be checked from a distance: permissions, native libraries, model
availability, and whether screen capture returns real pixels or just wallpaper.

Exit code 0 = ready. 1 = something blocking needs fixing.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

OK, WARN, FAIL, INFO = "ok", "warn", "FAIL", "info"
RESULTS: list[tuple[str, str, str]] = []
SYMBOL = {OK: "\033[32m ok \033[0m", WARN: "\033[33mwarn \033[0m",
          FAIL: "\033[31mFAIL \033[0m", INFO: "\033[36minfo \033[0m"}


def check(name: str, status: str, detail: str = "") -> None:
    RESULTS.append((name, status, detail))
    print(f"[{SYMBOL[status]}] {name}" + (f" — {detail}" if detail else ""))


def heading(text: str) -> None:
    print(f"\n\033[1m{text}\033[0m\n" + "-" * 62)


# --------------------------------------------------------------------- basics
def check_python() -> None:
    major, minor = sys.version_info[:2]
    version = (major, minor)
    if version < (3, 10):
        check(f"Python {major}.{minor}", FAIL, "too old — install 3.11, 3.12 or 3.13")
    elif version <= (3, 13):
        check(f"Python {major}.{minor}", OK, "supported (kokoro-onnx targets 3.10–3.13)")
    elif version == (3, 14):
        check(
            f"Python {major}.{minor}",
            WARN,
            "outside kokoro-onnx's declared range — fine if TTS works, "
            "otherwise rebuild the venv with 3.12",
        )
    else:
        check(f"Python {major}.{minor}", FAIL, "too new — install 3.12 or 3.13")


def check_packages() -> None:
    required = {
        "fastapi": "fastapi", "uvicorn": "uvicorn", "lancedb": "lancedb",
        "numpy": "numpy", "PIL": "pillow", "cryptography": "cryptography",
        "httpx": "httpx", "mss": "mss",
    }
    optional = {
        "faster_whisper": "faster-whisper",
        "kokoro_onnx": "kokoro-onnx",
        "livekit.wakeword": "livekit-wakeword",
        "sounddevice": "sounddevice",
    }
    for module, pip_name in required.items():
        try:
            __import__(module)
            check(f"package {pip_name}", OK)
        except Exception:
            check(f"package {pip_name}", FAIL, f"pip install {pip_name}")
    for module, pip_name in optional.items():
        try:
            __import__(module)
            check(f"package {pip_name}", OK)
        except Exception as exc:
            check(f"package {pip_name}", WARN, f"not installed ({type(exc).__name__})")


def check_models() -> None:
    root = Path(__file__).resolve().parents[1]
    for rel, label in (
        ("models/kokoro/kokoro-v1.0.onnx", "Kokoro model"),
        ("models/kokoro/voices-v1.0.bin", "Kokoro voices"),
        ("models/wakeword/hey_echo.onnx", "Wake-word model"),
    ):
        path = root / rel
        if path.exists():
            size = path.stat().st_size
            note = ""
            if "wakeword" in rel:
                note = " (placeholder — train 'Hey Echo')"
            check(label, OK, f"{size / 1e6:.1f} MB{note}")
        else:
            check(label, WARN, f"missing: {rel}")


# --------------------------------------------------------------------- ollama
def check_ollama() -> None:
    import urllib.request

    host = os.environ.get("ECHOMEM_OLLAMA_HOST", "http://127.0.0.1:11434")
    try:
        with urllib.request.urlopen(f"{host}/api/tags", timeout=5) as resp:
            import json

            tags = json.loads(resp.read()).get("models", [])
    except Exception as exc:
        check("Ollama daemon", FAIL, f"{host} unreachable — start it ({type(exc).__name__})")
        return

    check("Ollama daemon", OK, f"{len(tags)} model(s) installed")
    names = {str(m.get("name", "")) for m in tags} | {str(m.get("model", "")) for m in tags}
    wanted = [
        os.environ.get("ECHOMEM_CHAT_MODEL", "qwen3.5:2b-q4_K_M"),
        os.environ.get("ECHOMEM_EMBED_MODEL", "nomic-embed-text:v1.5"),
    ]
    for model in wanted:
        present = model in names or f"{model}:latest" in names
        check(
            f"model {model}",
            OK if present else FAIL,
            "installed" if present else f"run: ollama pull {model}",
        )


# --------------------------------------------------------------------- audio
def check_audio() -> None:
    try:
        import sounddevice as sd  # type: ignore

        devices = sd.query_devices()
        inputs = [d for d in devices if d.get("max_input_channels", 0) > 0]
        outputs = [d for d in devices if d.get("max_output_channels", 0) > 0]
        check("Microphone", OK if inputs else WARN,
              f"{len(inputs)} input device(s)" if inputs else "no input device")
        check("Speaker", OK if outputs else WARN,
              f"{len(outputs)} output device(s)" if outputs else "no output device")
    except Exception as exc:
        check("Audio devices", WARN, f"sounddevice unavailable: {type(exc).__name__} ({exc})")


# ------------------------------------------------------------------ espeak
def check_espeak() -> None:
    system = platform.system()
    if system == "Darwin":
        candidates = list(Path("/opt/homebrew/Cellar/espeak-ng").glob("*/lib/libespeak-ng*.dylib"))
        candidates += list(Path("/usr/local/Cellar/espeak-ng").glob("*/lib/libespeak-ng*.dylib"))
        env_path = os.environ.get("PHONEMIZER_ESPEAK_LIBRARY")
        if env_path and Path(env_path).exists():
            check("espeak-ng library", OK, env_path)
        elif candidates:
            check(
                "espeak-ng library",
                WARN,
                f'found but environment variable is not set — export PHONEMIZER_ESPEAK_LIBRARY="{candidates[0]}"',
            )
        else:
            check("espeak-ng library", FAIL, "brew install espeak-ng")
    elif system == "Windows":
        default = Path(r"C:\Program Files\eSpeak NG\libespeak-ng.dll")
        if os.environ.get("PHONEMIZER_ESPEAK_LIBRARY") or default.exists():
            check("espeak-ng", OK, "found")
        else:
            check("espeak-ng", FAIL, "install espeak-ng X64 .msi and set PHONEMIZER_ESPEAK_LIBRARY")
    else:
        check("espeak-ng", OK if shutil.which("espeak-ng") else WARN,
              "installed" if shutil.which("espeak-ng") else "dnf/apt install espeak-ng")


# -------------------------------------------------------------- screen capture
def check_screen_capture() -> None:
    """The one check that matters most: are we capturing pixels or wallpaper?"""
    try:
        import mss  # type: ignore
        import numpy as np
    except Exception as exc:
        check("Screen capture", FAIL, f"mss/numpy unavailable: {exc}")
        return

    try:
        # mss >= 10 renamed mss.mss() to mss.MSS()
        factory = getattr(mss, "MSS", None) or getattr(mss, "mss")
        with factory() as sct:
            monitor = sct.monitors[min(1, len(sct.monitors) - 1)]
            image = np.array(sct.grab(monitor))
    except Exception as exc:
        check("Screen capture", FAIL, f"grab failed: {exc}")
        return

    stddev = float(image.std())
    unique = len(np.unique(image.reshape(-1, image.shape[-1]), axis=0))
    if stddev < 3.0 or unique < 8:
        system = platform.system()
        if system == "Darwin":
            fix = ("grant Screen Recording to your terminal/VS Code in System Settings → "
                   "Privacy & Security, then QUIT and relaunch it")
        elif system == "Linux":
            fix = "you are likely on Wayland — log in with 'GNOME on Xorg'"
        else:
            fix = "check display/capture permissions"
        check(
            "Screen capture",
            FAIL,
            f"captured a flat image (stddev={stddev:.1f}, {unique} colours) — {fix}",
        )
    else:
        check("Screen capture", OK, f"real pixels (stddev={stddev:.1f}, {unique} colours)")


def check_window_title() -> None:
    """macOS needs Accessibility for osascript System Events."""
    if platform.system() != "Darwin":
        return
    try:
        script = ('tell application "System Events" to set frontApp to '
                  "name of first application process whose frontmost is true\nreturn frontApp")
        result = subprocess.run(["osascript", "-e", script], capture_output=True,
                                text=True, timeout=8)
        if result.returncode == 0 and result.stdout.strip():
            check("Window title (Accessibility)", OK, f"front app: {result.stdout.strip()}")
        else:
            check("Window title (Accessibility)", FAIL,
                  "grant Accessibility to your terminal/VS Code, then relaunch")
    except Exception as exc:
        check("Window title (Accessibility)", FAIL, f"osascript failed: {exc}")


# ------------------------------------------------------------------ resources
def check_resources() -> None:
    # psutil is optional — fall back to the stdlib so this section never
    # silently prints nothing.
    try:
        total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / (1024 ** 3)
    except Exception:
        total = None
    try:
        free = shutil.disk_usage(str(Path.home())).free / (1024 ** 3)
    except Exception:
        free = None

    if total:
        # EchoMem supports exactly three memory tiers. Allow for the small
        # difference between marketed RAM and the value reported by the OS.
        if total >= 7.0:
            check("RAM", OK, f"{total:.1f} GB — Performance: qwen3.5:2b-q4_K_M")
        elif total >= 5.0:
            check("RAM", OK, f"{total:.1f} GB — Balanced: qwen3.5:2b-q4_K_M")
        else:
            check("RAM", WARN, f"{total:.1f} GB — Lite: qwen3.5:0.8b")
    if free:
        check("Disk", OK if free > 8 else WARN, f"{free:.1f} GB free (models need ~4 GB)")


def check_session() -> None:
    if platform.system() != "Linux":
        return
    session = os.environ.get("XDG_SESSION_TYPE", "unknown")
    if session == "x11":
        check("Display session", OK, "X11 — mss will work")
    elif session == "wayland":
        check("Display session", WARN, "Wayland — screen capture will FAIL; use 'GNOME on Xorg'")
    else:
        check("Display session", INFO, f"unknown ({session}) — headless?")


# ----------------------------------------------------------------------- main
def main() -> int:
    print("\nEchoMem preflight — " + platform.platform())
    heading("Runtime")
    check_python()
    check_packages()

    heading("Local models")
    check_ollama()
    check_models()

    heading("Native services")
    check_espeak()
    check_audio()

    heading("Capture")
    check_session()
    check_screen_capture()
    check_window_title()

    heading("Resources")
    check_resources()

    failures = [r for r in RESULTS if r[1] == FAIL]
    warnings = [r for r in RESULTS if r[1] == WARN]
    print("-" * 62)
    print(f"{len(RESULTS) - len(failures) - len(warnings)} ok, "
          f"{len(warnings)} warned, {len(failures)} failed\n")

    if failures:
        print("Blocking issues — fix these first:")
        for name, _, detail in failures:
            print(f"  ✗ {name}: {detail}")
        print()
        return 1

    print("Ready. Start the backend with:")
    print("    cd backend && uvicorn main:app --host 127.0.0.1 --port 8000")
    if warnings:
        print("\nNon-blocking warnings:")
        for name, _, detail in warnings:
            print(f"  ! {name}: {detail}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
