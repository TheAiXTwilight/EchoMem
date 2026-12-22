#!/usr/bin/env python3
"""Install every available EchoMem model required by the detected profile.

The only component this cannot manufacture is the project-trained Hey Echo ONNX
classifier. Supply it with --wake-model-file/--wake-model-url or place it at
models/wakeword/hey_echo.onnx before running.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Running `python scripts/install_models.py` puts scripts/, not the repository
# root, on sys.path. Add the root explicitly before importing backend modules.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
MODELS = ROOT / "models"
OLLAMA = "http://127.0.0.1:11434"

PIPER_FILES = {
    "en_US-lessac-medium.onnx": "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx?download=true",
    "en_US-lessac-medium.onnx.json": "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx.json?download=true",
}
KOKORO_FILES = {
    "kokoro-v1.0.onnx": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx",
    "voices-v1.0.bin": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin",
}


def run(command: list[str], label: str) -> None:
    print(f"\n==> {label}")
    result = subprocess.run(command)
    if result.returncode:
        raise RuntimeError(f"{label} failed with exit code {result.returncode}")


def download(url: str, destination: Path, expected_sha256: str | None = None) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.is_file() and destination.stat().st_size > 1024:
        if not expected_sha256 or sha256(destination) == expected_sha256.lower():
            print(f"    ready: {destination.relative_to(ROOT)}")
            return
    partial = destination.with_suffix(destination.suffix + ".part")
    request = urllib.request.Request(url, headers={"User-Agent": "EchoMem-Installer/1"})
    print(f"    downloading {destination.name}")
    try:
        with urllib.request.urlopen(request, timeout=120) as response, partial.open("wb") as handle:
            total = int(response.headers.get("Content-Length", 0) or 0)
            completed = 0
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                handle.write(chunk)
                completed += len(chunk)
                if total:
                    print(f"\r    {completed * 100 // total:3d}%", end="", flush=True)
        print()
    except Exception:
        partial.unlink(missing_ok=True)
        raise
    if partial.stat().st_size < 1024:
        partial.unlink(missing_ok=True)
        raise RuntimeError(f"downloaded file is unexpectedly small: {destination.name}")
    digest = sha256(partial)
    if expected_sha256 and digest != expected_sha256.lower():
        partial.unlink(missing_ok=True)
        raise RuntimeError(f"SHA-256 mismatch for {destination.name}")
    os.replace(partial, destination)
    print(f"    installed {destination.relative_to(ROOT)} sha256={digest}")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def pull_ollama(model: str) -> None:
    print(f"\n==> Ollama: {model}")
    request = urllib.request.Request(
        f"{OLLAMA}/api/pull",
        data=json.dumps({"name": model, "stream": True}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=3600) as response:
        for raw in response:
            try:
                item = json.loads(raw)
                total = int(item.get("total", 0) or 0)
                completed = int(item.get("completed", 0) or 0)
                progress = f" {completed * 100 // total}%" if total else ""
                print(f"\r    {item.get('status', '')}{progress:>5}", end="", flush=True)
            except (ValueError, ZeroDivisionError):
                continue
    print()


def install_dependencies() -> None:
    """Install the single canonical dependency set from requirements.txt."""
    run(
        [sys.executable, "-m", "pip", "install", "-r", str(ROOT / "requirements.txt")],
        "Installing/verifying application and model runtimes",
    )


def initialize_ocr() -> None:
    print("\n==> RapidOCR")
    try:
        from rapidocr import RapidOCR
    except ImportError:
        from rapidocr_onnxruntime import RapidOCR
    RapidOCR()
    print("    READY")


def cache_whisper(model: str) -> None:
    print(f"\n==> faster-whisper {model}")
    from faster_whisper import WhisperModel
    instance = WhisperModel(model, device="cpu", compute_type="int8")
    del instance
    print("    READY")


def select_profile(requested: str) -> tuple[str, dict]:
    from backend.core.profile_manager import profile_manager
    profile_manager.initialise(requested)
    status = profile_manager.describe()
    return status["effective_profile"], status


def install_wake_model(args: argparse.Namespace) -> bool:
    destination = MODELS / "wakeword" / "hey_echo.onnx"
    if destination.is_file() and destination.stat().st_size > 1024:
        print("\n==> Hey Echo\n    READY")
        return True
    if args.wake_model_file:
        source = Path(args.wake_model_file).expanduser().resolve()
        if not source.is_file():
            raise RuntimeError(f"wake model not found: {source}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        print("\n==> Hey Echo\n    installed supplied model")
        return True
    if args.wake_model_url:
        download(args.wake_model_url, destination, args.wake_model_sha256)
        return True
    print("\n==> Hey Echo\n    BLOCKED: no trained Hey Echo model was supplied")
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=["auto", "lite", "balanced", "performance"], default="auto")
    parser.add_argument("--yes", action="store_true", help="skip the single download confirmation")
    parser.add_argument("--skip-dependencies", action="store_true")
    parser.add_argument("--wake-model-file")
    parser.add_argument("--wake-model-url")
    parser.add_argument("--wake-model-sha256")
    args = parser.parse_args()

    if sys.version_info[:2] not in {(3, 11), (3, 12)}:
        print(
            f"WARNING: running on Python {sys.version_info.major}.{sys.version_info.minor}; "
            "EchoMem will continue, but native AI/audio packages must be validated on this version.",
            file=sys.stderr,
        )

    try:
        # Profile code needs the backend dependencies. Bootstrap them first.
        if not args.skip_dependencies:
            install_dependencies()
        profile, selection = select_profile(args.profile)
        qwen = "qwen3.5:0.8b" if profile == "lite" else "qwen3.5:2b-q4_K_M"
        whisper = "tiny.en" if profile == "lite" else "base.en"
        plan = {
            "selection": selection,
            "components": [qwen, "nomic-embed-text:v1.5", "RapidOCR", f"faster-whisper {whisper}", "Piper", "Hey Echo"],
        }
        if profile == "performance":
            plan["components"].insert(-1, "Kokoro-82M")
        print("\n" + json.dumps(plan, indent=2))
        if not args.yes and input("\nInstall all available profile components now? [y/N] ").strip().lower() not in {"y", "yes"}:
            print("Cancelled; nothing else installed.")
            return 0

        pull_ollama(qwen)
        pull_ollama("nomic-embed-text:v1.5")
        initialize_ocr()
        cache_whisper(whisper)
        for filename, url in PIPER_FILES.items():
            download(url, MODELS / "piper" / filename)
        if profile == "performance":
            for filename, url in KOKORO_FILES.items():
                download(url, MODELS / "kokoro" / filename)
        wake_ready = install_wake_model(args)

        print("\n==> Installation summary")
        print(f"    profile: {profile}")
        print("    Qwen: READY\n    Nomic: READY\n    RapidOCR: READY")
        print(f"    faster-whisper {whisper}: READY\n    Piper: READY")
        print(f"    Kokoro: {'READY' if profile == 'performance' else 'not required'}")
        print(f"    Hey Echo: {'READY' if wake_ready else 'BLOCKED — trained model required'}")
        if not wake_ready:
            print("\nAll currently distributable models are installed. Typed/API activation works; wake-word activation remains blocked.")
            return 2
        print("\nAll profile models are installed.")
        return 0
    except urllib.error.URLError as exc:
        print(f"\nERROR: download/service connection failed: {exc}", file=sys.stderr)
        return 3
    except Exception as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        return 4


if __name__ == "__main__":
    raise SystemExit(main())
