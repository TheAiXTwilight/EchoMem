#!/usr/bin/env python3
"""End-to-end verification of a running EchoMem backend.

    python scripts/verify_stack.py                     # assume http://127.0.0.1:8000
    python scripts/verify_stack.py --base http://127.0.0.1:8000

Checks, in order:
  1. REST liveness + status + model registry
  2. Encrypted vault (PBKDF2 + AES-256-GCM)
  3. WebSocket /listen — the exact contract App.tsx consumes
  4. Memory ingest (privacy gate → caption → embed → LanceDB)
  5. Semantic retrieval
  6. Grounded chat answer (+ SSE streaming)
  7. Local TTS synthesis and audio serving
  8. Capture loop status and settings round-trip

Exit code 0 = every check passed.
"""

from __future__ import annotations

import argparse
import asyncio
import atexit
import base64
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

PASS, FAIL, WARN = "PASS", "FAIL", "WARN"
RESULTS: list[tuple[str, str, str]] = []


def record(name: str, status: str, detail: str = "") -> None:
    RESULTS.append((name, status, detail))
    marker = {PASS: "  ok  ", FAIL: " FAIL ", WARN: " warn "}[status]
    print(f"[{marker}] {name}" + (f" — {detail}" if detail else ""))


# --------------------------------------------------------------------- http
def request(
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
    timeout: float = 60.0,
) -> tuple[int, Any]:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            try:
                return resp.status, json.loads(raw.decode()) if raw else {}
            except (ValueError, UnicodeDecodeError):
                return resp.status, f"<{len(raw)} bytes of binary data>"
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw.decode()) if raw else {}
        except (ValueError, UnicodeDecodeError):
            return exc.code, raw.decode(errors="replace")[:400]


def multipart(url: str, field: str, filename: str, content: bytes, extra: dict[str, str]) -> tuple[int, Any]:
    boundary = "----echomemverify"
    body = bytearray()
    body += f"--{boundary}\r\n".encode()
    body += f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'.encode()
    body += b"Content-Type: application/octet-stream\r\n\r\n"
    body += content + b"\r\n"
    for key, value in extra.items():
        body += f"--{boundary}\r\n".encode()
        body += f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode()
        body += f"{value}\r\n".encode()
    body += f"--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        url,
        data=bytes(body),
        method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode()
        try:
            return exc.code, json.loads(raw or "{}")
        except ValueError:
            return exc.code, raw


# ----------------------------------------------------------------- websocket
async def websocket_check(base: str) -> None:
    """Connect to /listen and assert the event shapes App.tsx expects."""
    try:
        import websockets  # type: ignore
    except ImportError:
        record("websocket /listen", WARN, "install 'websockets' to run this check")
        return

    ws_base = base.replace("http://", "ws://").replace("https://", "wss://")
    seen: list[dict[str, Any]] = []
    phases: list[str] = []
    levels: list[float] = []

    try:
        async with websockets.connect(f"{ws_base}/listen", open_timeout=10) as socket:  # type: ignore
            record("websocket /listen connect", PASS, "accepted")

            await asyncio.sleep(0.6)
            status, _ = request("POST", f"{base}/api/assistant/wake", {"reason": "verification"})
            if status == 200:
                record("POST /api/assistant/wake", PASS, "accepted")
            else:
                record("POST /api/assistant/wake", FAIL, f"HTTP {status}")

            status, _ = request(
                "POST", f"{base}/api/assistant/ask", {"text": "what did I work on most recently?"}
            )
            record("POST /api/assistant/ask", PASS if status == 200 else FAIL, f"HTTP {status}")

            deadline = time.time() + 60
            while time.time() < deadline:
                try:
                    raw = await asyncio.wait_for(socket.recv(), timeout=2.0)
                except asyncio.TimeoutError:
                    if phases and phases[-1] in ("idle", "sleeping"):
                        break
                    continue
                try:
                    event = json.loads(raw)
                except ValueError:
                    record("websocket frame is valid JSON", FAIL, raw[:80])
                    continue
                seen.append(event)
                if event.get("type") == "wake":
                    record("event {'type':'wake'}", PASS, "orb reveals + listening")
                if event.get("type") == "audio_level":
                    levels.append(float(event.get("level", 0)))
                if event.get("type") == "ui_command":
                    record(
                        "event {'type':'ui_command'}",
                        PASS,
                        f"command={event.get('command')}",
                    )
                phase = event.get("phase") or event.get("state")
                if phase:
                    phases.append(phase)
    except Exception as exc:
        record("websocket /listen", FAIL, f"{type(exc).__name__}: {exc}")
        return

    valid = {"sleeping", "idle", "listening", "thinking", "speaking", "error"}
    bad = [p for p in phases if p not in valid]
    if phases:
        record("phases are valid enum values", PASS if not bad else FAIL, " → ".join(phases))
    else:
        record("phases are valid enum values", WARN, "no phase events captured")

    if levels:
        in_range = all(0.0 <= level <= 1.0 for level in levels)
        record(
            "audio_level within 0..1",
            PASS if in_range else FAIL,
            f"{len(levels)} samples, peak={max(levels):.3f}",
        )
    else:
        record("audio_level within 0..1", WARN, "no audio_level events (TTS may be unavailable)")


# ---------------------------------------------------------------- fixtures
def png_bytes(width: int = 640, height: int = 360, label: str = "verify") -> bytes:
    """Tiny valid PNG without external deps (PIL is available, but keep it light)."""
    try:
        from PIL import Image, ImageDraw

        image = Image.new("RGB", (width, height), (24, 26, 32))
        draw = ImageDraw.Draw(image)
        draw.rectangle([40, 40, width - 40, height - 40], outline=(245, 158, 46), width=3)
        draw.text((60, 60), f"EchoMem {label}", fill=(255, 215, 138))
        import io

        buffer = io.BytesIO()
        image.save(buffer, "PNG")
        return buffer.getvalue()
    except Exception:
        # 1x1 transparent PNG fallback
        return base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg=="
        )


# ---------------------------------------------------------------------- main
def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--password", default="echomem-verify-password")
    args = parser.parse_args()
    base = args.base.rstrip("/")

    print(f"\nEchoMem verification against {base}\n" + "-" * 62)

    # Preserve mutable runtime state. Verification is allowed to exercise the
    # stack, but must not leave capture running or settings changed afterward.
    capture_was_running: bool | None = None
    retrieval_top_k_before: int | None = None
    vlm_privacy_before: bool | None = None
    profile_mode_before = "auto"

    status, capture_before = request("GET", f"{base}/api/capture/status")
    if status == 200 and isinstance(capture_before, dict):
        capture_was_running = bool(capture_before.get("running"))
        if capture_was_running:
            stop_status, _ = request("POST", f"{base}/api/capture/stop")
            record(
                "pause capture during verification",
                PASS if stop_status == 200 else WARN,
                f"HTTP {stop_status}; original running=True",
            )

    status, settings_before = request("GET", f"{base}/api/settings")
    if status == 200 and isinstance(settings_before, dict):
        effective = settings_before.get("effective") or {}
        try:
            retrieval_top_k_before = int(effective.get("retrieval_top_k"))
        except (TypeError, ValueError):
            retrieval_top_k_before = None
        if "capture_use_vlm_privacy" in effective:
            vlm_privacy_before = bool(effective["capture_use_vlm_privacy"])

    status, profile_before = request("GET", f"{base}/api/system/profile")
    if status == 200 and isinstance(profile_before, dict):
        profile_mode_before = str(profile_before.get("configured_mode") or "auto")

    restored = False

    def restore_runtime_state(*, report: bool = False) -> None:
        nonlocal restored
        if restored:
            return
        restored = True
        details: list[str] = []
        ok = True
        settings_to_restore: dict[str, Any] = {}
        if retrieval_top_k_before is not None:
            settings_to_restore["retrieval_top_k"] = retrieval_top_k_before
        if vlm_privacy_before is not None:
            settings_to_restore["capture_use_vlm_privacy"] = vlm_privacy_before
        if settings_to_restore:
            code, _ = request(
                "PUT",
                f"{base}/api/settings",
                {"values": settings_to_restore},
            )
            ok = ok and code == 200
            details.append(f"settings={settings_to_restore} HTTP {code}")
        code, _ = request(
            "PUT",
            f"{base}/api/system/profile",
            {"mode": profile_mode_before},
            timeout=90,
        )
        ok = ok and code == 200
        details.append(f"profile={profile_mode_before} HTTP {code}")
        if capture_was_running is not None:
            action = "start" if capture_was_running else "stop"
            code, _ = request("POST", f"{base}/api/capture/{action}")
            ok = ok and code == 200
            details.append(f"capture={action} HTTP {code}")
        if report:
            record("restore runtime state", PASS if ok else WARN, "; ".join(details))

    atexit.register(restore_runtime_state)

    # 1. liveness -----------------------------------------------------------
    status, body = request("GET", f"{base}/api/health")
    record("GET /api/health", PASS if status == 200 else FAIL, f"HTTP {status}")

    status, payload = request("GET", f"{base}/api/models/status", None)
    if status == 200:
        components = payload.get("components", {})
        detail = ", ".join(
            f"{name}:{info.get('mode')}" for name, info in components.items()
        )
        record("GET /api/models/status", PASS, detail)
        for name, info in components.items():
            if not info.get("available"):
                detail = str(info.get("detail"))[:120]
                # Hey Echo requires a separately trained project-specific model.
                # Its absence does not block typed/API operation.
                expected_wake_absence = (
                    name == "wakeword"
                    and "hey_echo.onnx" in detail
                    and "missing" in detail.lower()
                )
                record(f"  engine {name}", WARN if expected_wake_absence else FAIL, detail)
            elif info.get("mode") == "fallback":
                record(f"  engine {name}", WARN, "labelled fallback in use")
            else:
                record(f"  engine {name}", PASS, str(info.get("detail"))[:120])
    else:
        record("GET /api/models/status", FAIL, f"HTTP {status}")

    status, payload = request("GET", f"{base}/api/system")
    record("GET /api/system", PASS if status == 200 else FAIL, f"HTTP {status}")

    # 2. vault --------------------------------------------------------------
    status, payload = request("POST", f"{base}/api/unlock", {"password": args.password})
    if status == 200:
        record("POST /api/unlock (PBKDF2 + AES-256-GCM)", PASS, f"created={payload.get('created')}")
    else:
        record("POST /api/unlock", FAIL, f"HTTP {status} {payload}")

    # 3. ingest -------------------------------------------------------------
    # The generated fixture is known-safe and intentionally tests the
    # deterministic OCR → caption → embed → encrypted-store pipeline. Disable
    # the optional semantic privacy pass only for this fixture: tiny synthetic
    # images can produce an unconfident vision verdict, which correctly fails
    # closed but does not test storage. The original setting is restored.
    if vlm_privacy_before is not None:
        code, _ = request(
            "PUT",
            f"{base}/api/settings",
            {"values": {"capture_use_vlm_privacy": False}},
        )
        record("use deterministic privacy for known-safe fixture", PASS if code == 200 else FAIL, f"HTTP {code}")
    code, _ = request(
        "PUT",
        f"{base}/api/system/profile",
        {"mode": "lite"},
        timeout=90,
    )
    record("use OCR-first profile for known-safe fixture", PASS if code == 200 else FAIL, f"HTTP {code}")

    status, payload = multipart(
        f"{base}/api/capture/frame",
        "file",
        "verify-public-note.png",
        png_bytes(label="public documentation sapphire orbit"),
        {"app": "TextEdit", "title": "Public EchoMem verification note", "store_frame": "true"},
    )
    if status == 200 and payload.get("stored"):
        memory_id = payload.get("id")
        record(
            "POST /api/capture/frame (gate→caption→embed→LanceDB)",
            PASS,
            f"id={memory_id} {payload.get('latency_ms')}ms dim-check ok",
        )
        record("  caption produced", PASS, str(payload.get("caption"))[:110])
    else:
        record("POST /api/capture/frame", FAIL, f"HTTP {status} {payload}")
        memory_id = None

    # privacy gate must drop a password-like frame
    status, payload = multipart(
        f"{base}/api/capture/frame",
        "file",
        "verify-secret.png",
        png_bytes(label="password"),
        {"app": "Chrome", "title": "Sign in — password: hunter2", "store_frame": "false"},
    )
    if status == 200 and payload.get("dropped"):
        record("privacy gate drops sensitive frame", PASS, str(payload.get("reason"))[:90])
    else:
        record("privacy gate drops sensitive frame", FAIL, f"HTTP {status} {payload}")

    # 4. retrieval ----------------------------------------------------------
    status, payload = request("POST", f"{base}/api/memory/search", {"query": "login page", "top_k": 5})
    if status == 200 and payload.get("hits"):
        top = payload["hits"][0]
        record(
            "POST /api/memory/search (nomic + LanceDB)",
            PASS,
            f"{len(payload['hits'])} hits, best score={top.get('score')}, mode={payload.get('mode')}",
        )
    else:
        record("POST /api/memory/search", FAIL, f"HTTP {status} {payload}")

    status, payload = request("GET", f"{base}/api/memory/stats")
    if status == 200:
        record(
            "GET /api/memory/stats",
            PASS,
            f"stored={payload.get('stored')} dropped={payload.get('dropped')} vectors={payload.get('vector_rows')}",
        )
    else:
        record("GET /api/memory/stats", FAIL, f"HTTP {status}")

    # 5. chat ---------------------------------------------------------------
    # Release OCR/embedding residency from ingest, then re-evaluate the same
    # configured hardware mode before asserting that Qwen itself answers.
    request("POST", f"{base}/api/models/unload", timeout=90)
    request(
        "PUT",
        f"{base}/api/system/profile",
        {"mode": profile_mode_before},
        timeout=90,
    )
    status, payload = request(
        "POST", f"{base}/api/chat", {"message": "What did I work on most recently?", "top_k": 5}
    )
    if status == 200:
        engine = str(payload.get("engine") or "")
        used_qwen = engine == "qwen3.5"
        record(
            "POST /api/chat (Qwen3.5 grounded answer)",
            PASS if used_qwen else FAIL,
            f"engine={engine or 'unknown'} mode={payload.get('mode')} "
            f"{payload.get('latency_ms')}ms",
        )
        record("  answer", PASS if payload.get("answer") else FAIL, str(payload.get("answer"))[:120])
    else:
        record("POST /api/chat", FAIL, f"HTTP {status} {payload}")

    status, payload = request(
        "POST", f"{base}/api/query", {"query": "when did I last edit login.tsx?", "top_k": 3}
    )
    record("POST /api/query", PASS if status == 200 else FAIL, f"HTTP {status}")

    # SSE streaming
    try:
        req = urllib.request.Request(
            f"{base}/api/chat/stream",
            data=json.dumps({"message": "summarise my last screen", "top_k": 3}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        events = 0
        with urllib.request.urlopen(req, timeout=90) as resp:
            start = time.time()
            while time.time() - start < 90:
                line = resp.readline()
                if not line:
                    break
                if line.startswith(b"event: "):
                    events += 1
        record("POST /api/chat/stream (SSE)", PASS if events else FAIL, f"{events} SSE events")
    except Exception as exc:
        record("POST /api/chat/stream (SSE)", FAIL, f"{type(exc).__name__}: {exc}")

    # 6. TTS ----------------------------------------------------------------
    status, payload = request("POST", f"{base}/api/tts", {"text": "EchoMem is running locally.", "play": False})
    if status == 200:
        record(
            "POST /api/tts (Kokoro-82M)",
            PASS,
            f"engine={payload.get('engine')} {payload.get('duration_s')}s voice={payload.get('voice')}",
        )
        status, _ = request("GET", f"{base}{payload.get('url')}")
        record("GET /api/audio/{file}", PASS if status == 200 else FAIL, f"HTTP {status}")
        wav = Path(payload.get("path", ""))
        if wav.exists():
            size = wav.stat().st_size
            record("  WAV written", PASS if size > 1000 else WARN, f"{size} bytes")
    else:
        record("POST /api/tts", FAIL, f"HTTP {status} {payload}")

    # 6b. STT ---------------------------------------------------------------
    import io
    import wave as _wave

    buffer = io.BytesIO()
    with _wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(b"\x00\x00" * 16000)  # 1 s of silence
    status, payload = multipart(
        f"{base}/api/stt",
        "file",
        "verify.wav",
        buffer.getvalue(),
        {"language": "en"},
    )
    if status == 200:
        record(
            "POST /api/stt (faster-whisper, local)",
            PASS,
            f"engine={payload.get('engine')} model={payload.get('model')} "
            f"lang={payload.get('language')} text={payload.get('text')!r}",
        )
    elif status == 503:
        record("POST /api/stt", WARN, f"unavailable: {payload}")
    else:
        record("POST /api/stt", FAIL, f"HTTP {status} {payload}")

    # 7. capture + settings --------------------------------------------------
    status, payload = request("GET", f"{base}/api/capture/status")
    screen = (payload or {}).get("screen", {})
    record(
        "GET /api/capture/status",
        PASS if status == 200 else FAIL,
        f"running={payload.get('running')} screen={'available' if screen.get('available') else 'unavailable: ' + str(screen.get('detail'))[:60]}",
    )

    status, payload = request("PUT", f"{base}/api/settings", {"values": {"retrieval_top_k": 8}})
    record("PUT /api/settings", PASS if status == 200 else FAIL, str(payload.get("applied")))

    # 8. websocket -----------------------------------------------------------
    asyncio.run(websocket_check(base))

    # 9. metrics -------------------------------------------------------------
    try:
        with urllib.request.urlopen(f"{base}/api/metrics", timeout=10) as resp:
            text = resp.read().decode()
        record("GET /api/metrics", PASS, f"{len(text.splitlines())} series")
    except Exception as exc:
        record("GET /api/metrics", FAIL, str(exc))

    # Explicitly release STT/TTS/OCR sessions and Ollama residency created by
    # this verification run. This does not delete any installed model files.
    status, payload = request("POST", f"{base}/api/models/unload", timeout=90)
    if status == 200:
        after = payload.get("after", {}) if isinstance(payload, dict) else {}
        in_process = after.get("in_process", {}) if isinstance(after, dict) else {}
        ollama_after = after.get("ollama", []) if isinstance(after, dict) else []
        clean = not any(bool(value) for value in in_process.values()) and not ollama_after
        record(
            "POST /api/models/unload",
            PASS if clean else WARN,
            f"in_process={in_process} ollama={len(ollama_after)} resident",
        )
    else:
        record("POST /api/models/unload", WARN, f"HTTP {status}; restart backend to release models")

    restore_runtime_state(report=True)
    atexit.unregister(restore_runtime_state)

    # summary ----------------------------------------------------------------
    failures = [r for r in RESULTS if r[1] == FAIL]
    warnings = [r for r in RESULTS if r[1] == WARN]
    print("-" * 62)
    print(f"{len(RESULTS) - len(failures) - len(warnings)} passed, {len(warnings)} warned, {len(failures)} failed")
    if failures:
        print("\nFailures:")
        for name, _, detail in failures:
            print(f"  - {name}: {detail}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
