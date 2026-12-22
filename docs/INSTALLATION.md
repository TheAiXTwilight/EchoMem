# Installation

EchoMem supports Windows, macOS and Linux desktop systems with 4, 6 or 8 GB RAM. All inference remains local.

## Prerequisites

- Python 3.11 or 3.12 recommended
- Node.js 20+
- Rust stable and Tauri system prerequisites for desktop builds
- Ollama with a build verified to accept Qwen3.5 image input
- A microphone and screen-capture permission for voice/passive memory

## Common setup

From the repository root:

```bash
python -m venv .venv
```

Activate the environment.

Windows PowerShell:

```powershell
.venv\Scripts\Activate.ps1
```

macOS/Linux:

```bash
source .venv/bin/activate
```

Install dependencies and models:

```bash
python -m pip install --upgrade pip
pip install -r requirements.txt
npm --prefix frontend ci
python scripts/install_models.py --profile auto
```

The installer displays its selection, asks for consent, and downloads the required Ollama VLM and embedding model. It does not yet download Piper, Kokoro or the custom wake model. Use `--profile lite`, `balanced`, or `performance` only when deliberately overriding detection.

## Model files not stored by Ollama

Expected paths:

```text
models/kokoro/kokoro-v1.0.onnx
models/kokoro/voices-v1.0.bin
models/piper/en_US-lessac-medium.onnx
models/piper/en_US-lessac-medium.onnx.json
models/wakeword/hey_echo.onnx
```

See `docs/MODELS.md`. Do not commit model weights.

## Run

Backend:

```bash
python -m backend.main
```

Frontend development server:

```bash
npm --prefix frontend run dev
```

Tauri development shell:

```bash
npm --prefix frontend run tauri dev
```

## Windows

Install Microsoft C++ build tools, Rust MSVC, WebView2 and PortAudio support required by your Python audio wheel. Grant microphone and screen-capture access. Windows Defender and other applications affect available RAM; trust EchoMem calibration rather than installed RAM alone.

## macOS

Install Xcode command-line tools and grant Screen Recording and Microphone permissions in System Settings. Apple Silicon is reported as `macos-arm64-metal`; unified memory is still shared by the OS, GPU and applications.

## Linux

Install the Tauri WebKitGTK prerequisites appropriate to the distribution plus PortAudio. Wayland screen capture may require portal support. EchoMem uses `MemAvailable` and swap/pressure information rather than `MemFree` alone.

## Verification

```bash
python scripts/preflight.py
python scripts/verify_stack.py
npm --prefix frontend run build
```

A successful source build does not replace physical-device model tests.

