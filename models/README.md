# Local model files

Downloaded model weights are intentionally excluded from Git.

Expected repository-local paths:

```text
models/
├── kokoro/
│   ├── kokoro-v1.0.onnx
│   └── voices-v1.0.bin
├── piper/
│   ├── en_US-lessac-medium.onnx
│   └── en_US-lessac-medium.onnx.json
└── wakeword/
    └── hey_echo.onnx
```

Ollama stores these outside this directory:

- Lite: `qwen3.5:0.8b`
- Balanced/Performance: `qwen3.5:2b-q4_K_M`
- All profiles: `nomic-embed-text:v1.5`

Use:

```bash
python scripts/install_models.py --profile auto
```

The installer must ask for consent and should verify checksums. Do not commit weights, voices, user recordings or training data.

`hey_echo.onnx` must be a genuinely trained and calibrated “Hey Echo” model. Do not rename or ship the pretrained “Hey LiveKit” model as though it recognized “Hey Echo”. Review every model and voice license before distribution.