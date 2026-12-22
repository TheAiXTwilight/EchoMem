# Local model stack

## Selected models

| Component | Lite 4 GB | Balanced 6 GB | Performance 8 GB |
|---|---|---|---|
| VLM/LLM | Qwen3.5 0.8B, on demand | Qwen3.5 2B Q4_K_M | Qwen3.5 2B Q4_K_M |
| Embedding | nomic-embed-text:v1.5 | same | same |
| OCR | RapidOCR/ONNX | same | same |
| STT | faster-whisper tiny.en INT8 | base.en INT8 | base.en INT8 |
| TTS | Piper | Piper | Kokoro-82M |
| Wake word | custom LiveKit Hey Echo | same | same |

Qwen3.5 is reused for screenshot captions and grounded answers. The 0.8B model is not the default passive captioner: Lite remains OCR/extractive-first. Qwen3.5 4B is excluded because system RAM must also support the OS, active applications, context cache, OCR, embeddings, storage and audio.

Nomic remains the default embedding model for its footprint. Replacing it requires a project-specific retrieval benchmark and a vector-index migration because embedding dimensions/geometry may change.

RapidOCR provides deterministic visible text before semantic privacy decisions. A VLM is never the sole password/OTP/payment-secret detector.

## Expected paths

Ollama manages Qwen and Nomic in its own model store. Repository-local weights use:

```text
models/kokoro/kokoro-v1.0.onnx
models/kokoro/voices-v1.0.bin
models/piper/en_US-lessac-medium.onnx
models/piper/en_US-lessac-medium.onnx.json
models/wakeword/hey_echo.onnx
```

## Installation policy

Downloads require user consent. The installer must show model, profile, source, license, download size and checksum. Never silently upgrade or download a larger model. Automatic safety downgrades are allowed; automatic model upgrades are not.

## Release blockers

- Verify Qwen image input through the exact shipped Ollama version on each OS.
- Train and calibrate a real `Hey Echo` ONNX model; a renamed `Hey LiveKit` model is not acceptable.
- Validate Piper and Kokoro output with actual weights.
- Compare Qwen 0.8B/2B on the EchoMem screenshot/privacy corpus.
- Benchmark faster-whisper on Indian English, product/file names and noisy laptop audio.
