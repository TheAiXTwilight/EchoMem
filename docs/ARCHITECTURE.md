# Architecture

## Product flow

```text
screen capture → pHash change filter → OCR/privacy gate → caption → embed → store
user wake/text → STT → retrieve → grounded answer → TTS
```

The React/Tauri overlay consumes backend WebSocket events. AI inference remains in the Python backend.

## Resource selection

`backend/core/system_info.py` detects the platform and resource snapshot. `backend/core/profile_manager.py` selects one of the immutable definitions in `backend/core/profiles.py`.

- Below approximately 5 GB reported RAM: Lite
- Approximately 5–7 GB: Balanced
- At least approximately 7 GB: Performance, the highest supported tier

The tolerance accounts for machines that report slightly less than nominal capacity. OS/architecture is recorded, but measured available memory and pressure are authoritative.

Runtime states are separate from profiles:

- **Normal:** profile defaults
- **Conservative:** lower context/resolution, slower capture and zero VLM keep-alive
- **Protected:** OCR-first ingestion, extractive answers, passive VLM disabled, heavy engines unloaded

Recovery uses hysteresis to avoid model thrashing.

## Model lifecycle

The registry resolves OCR, VLM, embedding, STT, TTS and wake-word engines. Heavy models must not all remain resident on low-memory systems. Wake word remains available; screenshot and voice work are serialized where possible.

Ollama serves Qwen3.5 and Nomic. In-process wrappers load speech/OCR models lazily and provide unload hooks. Availability, installed status and loaded status should remain distinct.

## Privacy boundary

Window rules and OCR precede generative analysis. Sensitive screens are deleted before caption, embedding or frame storage. Semantic classification can only make the decision stricter. Failure of a required privacy component fails closed.

## Storage

SQLite stores metadata and settings. LanceDB stores vectors. AES-256-GCM protects configured frame/text data while the vault is unlocked. Runtime databases, frames, audio and keys are excluded from source control.

## Interfaces

- REST under `/api`
- WebSocket event stream at `/listen`
- Tauri overlay on localhost
- No cloud inference service
