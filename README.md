# EchoMem

EchoMem is a privacy-first, fully local screen-memory assistant for low-end laptops. It captures changed screens, rejects sensitive content before storage, creates searchable memories, and answers grounded questions by text or voice. No cloud AI service is used.

## Supported resource profiles

| Profile | Nominal RAM | Multimodal model | Ingestion and answers | Voice |
|---|---:|---|---|---|
| **Lite** | 4 GB | Qwen3.5 0.8B, on demand only | RapidOCR-first memories and extractive answers | faster-whisper tiny.en + Piper |
| **Balanced** | 6 GB | Qwen3.5 2B Q4_K_M | Sequential OCR/VLM ingestion and grounded generation | faster-whisper base.en + Piper |
| **Performance** | 8 GB | Qwen3.5 2B Q4_K_M | Full background pipeline with controlled residency | faster-whisper base.en + Kokoro-82M |

Every profile uses `nomic-embed-text:v1.5`, RapidOCR/ONNX Runtime, and a custom LiveKit `Hey Echo` wake model. Qwen3.5 4B is intentionally outside the supported 4–8 GB product range.

EchoMem detects RAM, OS, architecture, available memory, swap and memory pressure. RAM selects the product profile; measured pressure can temporarily move operation through Normal, Conservative and Protected states. macOS, Windows and Linux are not assumed to be equivalent merely because installed RAM matches.

## Privacy pipeline

```text
window/application rules
→ deterministic local OCR
→ secret and PII rules
→ optional semantic VLM check and caption
→ final deterministic check
→ local embedding and encrypted storage
```

If OCR or a required privacy check cannot run, passive ingestion fails closed. Lite and Protected operation do not require a generative model for ingestion or answers.

## Technology

- FastAPI backend
- React, TypeScript, Vite and Tauri desktop overlay
- Ollama for Qwen3.5 and Nomic embeddings
- RapidOCR with ONNX Runtime
- faster-whisper INT8
- Piper and Kokoro-82M TTS
- LiveKit wake-word engine
- SQLite, LanceDB and AES-256-GCM encryption

## Development setup

Detailed platform instructions are in [`docs/INSTALLATION.md`](docs/INSTALLATION.md).

```bash
python -m venv .venv
```

Activate it and install the backend:

```bash
pip install -r requirements.txt
python scripts/install_models.py --profile auto  # installs the Ollama models
```

Then place the profile-specific Piper/Kokoro and trained Hey Echo files listed in
[`docs/MODELS.md`](docs/MODELS.md); the installer validates Ollama models only.

Install and build the frontend:

```bash
npm --prefix frontend ci
npm --prefix frontend run build
```

Run the backend from the repository root:

```bash
python -m backend.main
```

Run the frontend in another terminal:

```bash
npm --prefix frontend run dev
```

Backend documentation is available at `http://127.0.0.1:8000/api/docs`.

## Profile API

```http
GET /api/system/profile
GET /api/system/resources
PUT /api/system/profile
Content-Type: application/json

{"mode":"auto"}
```

Valid modes are `auto`, `lite`, `balanced`, and `performance`.

## Repository layout

```text
backend/                 FastAPI, capture, privacy, models, retrieval and storage
frontend/src/            React overlay
frontend/src-tauri/      Tauri desktop host
scripts/                 setup, model installation, verification and benchmarks
docs/                    maintained product and engineering documentation
models/                  local non-Ollama weights; actual weights are gitignored
data/                    runtime data; user data is gitignored
```

## Validation

Source compilation and a frontend production build are necessary but do not prove target-device performance. Before release, validate on real 4 GB, 6 GB and 8 GB Windows/macOS/Linux systems. Required measurements include peak RSS, memory pressure, swap, screenshot latency, privacy recall, retrieval quality, STT accuracy and wake-word false positives.

The release also requires:

- Verified Qwen3.5 image input through the shipped Ollama build
- A trained and calibrated `models/wakeword/hey_echo.onnx`
- Real Piper/Kokoro weights and playback tests
- Deterministic OCR/privacy corpus tests
- Evidence display and privacy controls in the frontend

## Documentation

- [Installation](docs/INSTALLATION.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Models](docs/MODELS.md)
- [API](docs/API.md)
- [Performance](docs/PERFORMANCE.md)
- [Privacy](docs/PRIVACY.md)
- [Testing](docs/TESTING.md)
- [Automatic model provisioning](docs/PROVISIONING.md)




