#!/usr/bin/env python3
"""Start EchoMem's local development stack on macOS, Windows, or Linux.

The launcher starts only missing components and stops only processes it owns:

1. Ollama
2. EchoMem FastAPI backend
3. Vite frontend, unless Tauri's beforeDevCommand manages it
4. Tauri desktop application

Run from any directory with:

    python scripts/run_all.py

For best results, invoke it with EchoMem's virtual-environment Python.
"""

from __future__ import annotations

import atexit
import getpass
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Sequence


ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"
LOG_DIR = ROOT / "data" / "logs"

BACKEND_URL = "http://127.0.0.1:8000"
OLLAMA_URL = "http://127.0.0.1:11434"
FRONTEND_URL = "http://127.0.0.1:5173"

IS_WINDOWS = os.name == "nt"


@dataclass
class OwnedProcess:
    name: str
    process: subprocess.Popen[bytes]
    log_handle: IO[bytes] | None = None


owned: list[OwnedProcess] = []
cleaning_up = False


def platform_label() -> str:
    if sys.platform == "darwin":
        return "macOS"
    if sys.platform.startswith("win"):
        return "Windows"
    if sys.platform.startswith("linux"):
        return "Linux"
    return sys.platform


def virtualenv_python() -> Path:
    candidates = (
        ROOT / ".venv" / "Scripts" / "python.exe",
        ROOT / ".venv" / "bin" / "python",
    )

    for candidate in candidates:
        if candidate.is_file():
            return candidate

    raise RuntimeError(
        "EchoMem virtual environment is missing. "
        "Create .venv and install backend dependencies first."
    )


def npm_command() -> str:
    name = "npm.cmd" if IS_WINDOWS else "npm"
    value = shutil.which(name)

    if not value:
        raise RuntimeError("npm is not available in PATH")

    return value


def cargo_available() -> bool:
    return shutil.which(
        "cargo.exe" if IS_WINDOWS else "cargo"
    ) is not None


def process_options() -> dict[str, object]:
    if IS_WINDOWS:
        return {
            "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP,
        }

    return {
        "start_new_session": True,
    }


def open_log(name: str) -> IO[bytes]:
    LOG_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    return (
        LOG_DIR / name
    ).open("ab", buffering=0)


def start_owned(
    name: str,
    command: Sequence[str],
    *,
    cwd: Path = ROOT,
    env: dict[str, str] | None = None,
    log_name: str,
) -> OwnedProcess:
    log_handle = open_log(log_name)

    print(
        f"Starting {name}: "
        + " ".join(command)
    )

    process = subprocess.Popen(
        list(command),
        cwd=str(cwd),
        env=env,
        stdin=None,
        stdout=log_handle,
        stderr=subprocess.STDOUT,
        **process_options(),
    )

    record = OwnedProcess(
        name=name,
        process=process,
        log_handle=log_handle,
    )
    owned.append(record)

    return record


def terminate(record: OwnedProcess) -> None:
    process = record.process

    if process.poll() is not None:
        if record.log_handle is not None:
            record.log_handle.close()
            record.log_handle = None
        return

    print(f"Stopping {record.name}...")

    try:
        if IS_WINDOWS:
            subprocess.run(
                [
                    "taskkill",
                    "/PID",
                    str(process.pid),
                    "/T",
                    "/F",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        else:
            os.killpg(
                process.pid,
                signal.SIGTERM,
            )
    except (OSError, ProcessLookupError):
        pass

    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        try:
            if IS_WINDOWS:
                process.kill()
            else:
                os.killpg(
                    process.pid,
                    signal.SIGKILL,
                )
        except (OSError, ProcessLookupError):
            pass

        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass

    if record.log_handle is not None:
        record.log_handle.close()
        record.log_handle = None


def cleanup() -> None:
    global cleaning_up

    if cleaning_up:
        return

    cleaning_up = True

    for record in reversed(owned):
        terminate(record)

    print("EchoMem processes started by this launcher are stopped.")


def handle_signal(
    signum: int,
    _frame: object,
) -> None:
    print()
    print(f"Received signal {signum}.")
    cleanup()
    raise SystemExit(128 + signum)


def url_ready(
    url: str,
    *,
    timeout: float = 1.0,
) -> bool:
    try:
        with urllib.request.urlopen(
            url,
            timeout=timeout,
        ) as response:
            return 200 <= response.status < 500
    except (
        OSError,
        urllib.error.URLError,
        TimeoutError,
    ):
        return False


def wait_for_url(
    name: str,
    url: str,
    *,
    timeout: float,
    process: OwnedProcess | None = None,
) -> None:
    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:
        if url_ready(url):
            print(f"{name} is ready: {url}")
            return

        if (
            process is not None
            and process.process.poll() is not None
        ):
            raise RuntimeError(
                f"{name} exited with status "
                f"{process.process.returncode}"
            )

        time.sleep(0.25)

    raise RuntimeError(
        f"{name} did not become ready within "
        f"{timeout:.0f} seconds"
    )


def bundled_ollama_candidates() -> tuple[Path, ...]:
    if IS_WINDOWS:
        return (
            ROOT / "tools" / "ollama-windows" / "ollama.exe",
            ROOT / "tools" / "ollama" / "ollama.exe",
        )

    if sys.platform == "darwin":
        return (
            ROOT
            / "tools"
            / "ollama-official-0.40.21"
            / "ollama",
            ROOT / "tools" / "ollama" / "ollama",
        )

    return (
        ROOT / "tools" / "ollama-linux" / "ollama",
        ROOT / "tools" / "ollama" / "ollama",
    )


def find_ollama() -> str:
    for candidate in bundled_ollama_candidates():
        if candidate.is_file():
            if IS_WINDOWS or os.access(
                candidate,
                os.X_OK,
            ):
                return str(candidate)

    system = shutil.which(
        "ollama.exe" if IS_WINDOWS else "ollama"
    )

    if system:
        return system

    raise RuntimeError(
        "Ollama is not running and no Ollama executable "
        "was found for this operating system."
    )


def start_ollama_if_needed() -> None:
    version_url = f"{OLLAMA_URL}/api/version"

    if url_ready(version_url):
        print("Using existing Ollama.")
        return

    executable = find_ollama()
    environment = dict(os.environ)
    environment["OLLAMA_HOST"] = "127.0.0.1:11434"

    record = start_owned(
        "Ollama",
        [executable, "serve"],
        env=environment,
        log_name="ollama-run-all.log",
    )

    wait_for_url(
        "Ollama",
        version_url,
        timeout=30,
        process=record,
    )


def start_backend_if_needed(
    python: Path,
) -> None:
    health_url = f"{BACKEND_URL}/api/health"

    if url_ready(health_url):
        print("Using existing EchoMem backend.")
        return

    record = start_owned(
        "EchoMem backend",
        [
            str(python),
            "-m",
            "uvicorn",
            "backend.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            "8000",
            "--log-level",
            "info",
        ],
        log_name="backend-run-all.log",
    )

    wait_for_url(
        "EchoMem backend",
        health_url,
        timeout=90,
        process=record,
    )


def tauri_manages_frontend() -> bool:
    path = (
        FRONTEND
        / "src-tauri"
        / "tauri.conf.json"
    )

    config = json.loads(
        path.read_text(
            encoding="utf-8",
            errors="strict",
        )
    )

    return bool(
        config.get(
            "build",
            {},
        ).get("beforeDevCommand")
    )


def unlock_vault_if_needed() -> None:
    """Securely unlock or initialise the local vault.

    The password is read with terminal echo disabled. It is never stored,
    logged, placed in command-line arguments, or exported to the environment.
    """
    status_url = f"{BACKEND_URL}/api/unlock/status"

    try:
        with urllib.request.urlopen(
            status_url,
            timeout=5.0,
        ) as response:
            status = json.load(response)
    except Exception as exc:
        raise RuntimeError(
            f"could not read vault status: {exc}"
        ) from exc

    required = bool(
        status.get("required", False)
    )
    initialised = bool(
        status.get("initialised", False)
    )
    unlocked = bool(
        status.get("unlocked", False)
    )

    print()
    print("Vault:")
    print(f"  required:    {required}")
    print(f"  initialised: {initialised}")
    print(f"  unlocked:    {unlocked}")

    if not required:
        print("Vault password is not required.")
        return

    if unlocked:
        print("Vault is already unlocked.")
        return

    if not sys.stdin.isatty():
        raise RuntimeError(
            "the vault is locked and no interactive terminal "
            "is available for secure password entry"
        )

    action = (
        "Create vault password"
        if not initialised
        else "Vault password"
    )

    for attempt in range(1, 4):
        password = getpass.getpass(
            f"{action}: "
        )

        if not password:
            print("Password cannot be empty.")
            continue

        body = json.dumps({
            "password": password,
        }).encode("utf-8")

        request = urllib.request.Request(
            f"{BACKEND_URL}/api/unlock",
            data=body,
            headers={
                "Content-Type": "application/json",
            },
            method="POST",
        )

        try:
            with urllib.request.urlopen(
                request,
                timeout=30.0,
            ) as response:
                payload = json.load(response)
        except urllib.error.HTTPError as exc:
            # Consume the response without printing it because an
            # authentication response should not be copied to logs.
            try:
                exc.read()
            except Exception:
                pass

            print(
                f"Vault unlock failed "
                f"(attempt {attempt} of 3)."
            )
            continue
        finally:
            password = ""
            body = b""

        if payload.get("unlocked") is True:
            print("Vault unlocked.")
            return

        print(
            f"Vault remained locked "
            f"(attempt {attempt} of 3)."
        )

    raise RuntimeError(
        "vault unlock failed after three attempts"
    )


def start_frontend_if_needed(
    npm: str,
) -> None:
    if tauri_manages_frontend():
        print(
            "Tauri beforeDevCommand will manage "
            "the Vite frontend."
        )
        return

    if url_ready(FRONTEND_URL):
        print("Using existing Vite frontend.")
        return

    record = start_owned(
        "Vite frontend",
        [
            npm,
            "run",
            "dev",
            "--",
            "--host",
            "127.0.0.1",
        ],
        cwd=FRONTEND,
        log_name="frontend-run-all.log",
    )

    wait_for_url(
        "Vite frontend",
        FRONTEND_URL,
        timeout=60,
        process=record,
    )


def run_tauri(npm: str) -> int:
    print()
    print("Starting Tauri...")
    print("Press Control-C to stop the stack.")
    print()

    command = [
        npm,
        "run",
        "tauri",
        "--",
        "dev",
    ]

    process = subprocess.Popen(
        command,
        cwd=str(FRONTEND),
        stdin=None,
        **process_options(),
    )

    record = OwnedProcess(
        name="Tauri",
        process=process,
    )
    owned.append(record)

    return process.wait()


def validate_environment() -> tuple[Path, str]:
    python = virtualenv_python()
    npm = npm_command()

    if not (
        FRONTEND / "node_modules"
    ).is_dir():
        raise RuntimeError(
            "frontend/node_modules is missing. "
            "Run 'npm ci' inside frontend first."
        )

    if not cargo_available():
        raise RuntimeError(
            "Cargo is not available in PATH."
        )

    if not (
        FRONTEND
        / "src-tauri"
        / "tauri.conf.json"
    ).is_file():
        raise RuntimeError(
            "Tauri configuration is missing."
        )

    return python, npm


def main() -> int:
    print("=" * 60)
    print("EchoMem cross-platform development launcher")
    print(f"Platform: {platform_label()}")
    print(f"Repository: {ROOT}")
    print("=" * 60)
    print()

    python, npm = validate_environment()

    start_ollama_if_needed()
    start_backend_if_needed(python)
    unlock_vault_if_needed()
    start_frontend_if_needed(npm)

    print()
    print("Stack endpoints:")
    print(f"  Ollama:  {OLLAMA_URL}")
    print(f"  Backend: {BACKEND_URL}")
    print(f"  Health:  {BACKEND_URL}/api/health")
    print()

    return run_tauri(npm)


if __name__ == "__main__":
    atexit.register(cleanup)

    signal.signal(
        signal.SIGINT,
        handle_signal,
    )

    if hasattr(signal, "SIGTERM"):
        signal.signal(
            signal.SIGTERM,
            handle_signal,
        )

    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        cleanup()
        raise SystemExit(130)
    except Exception as exc:
        print(
            f"Launcher failed: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        cleanup()
        raise SystemExit(1)
