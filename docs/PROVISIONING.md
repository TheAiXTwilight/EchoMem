# Hardware-aware model provisioning

EchoMem now has the planning foundation for automatic model installation.

## Current milestone

Implemented:

- `models/manifest.json` as the profile/component source of truth
- Strict manifest validation and safe destinations
- Hardware-aware Lite/Balanced/Performance planning
- Installed-component discovery for Ollama, Python OCR, Whisper cache and local files
- Download/installed-size and disk-margin calculation
- License and automation-readiness reporting
- Atomic, resumable-state foundation at `data/provisioning/state.json`
- `GET /api/provision/status`
- `POST /api/provision/plan` with `{ "profile": "auto" }`

The planner does not download files yet. It intentionally blocks automatic start when an external artifact lacks a verified URL and SHA-256 checksum. Piper, Kokoro checksums and the project-hosted trained Hey Echo artifact must be finalized before enabling unattended downloads.

## Example

```bash
curl -X POST http://127.0.0.1:8000/api/provision/plan \
  -H 'Content-Type: application/json' \
  -d '{"profile":"auto"}'
```

The response includes detected hardware, recommendation, selected profile, components, installed/missing status, estimated bytes, free disk, safety margin and warnings.

## Next implementation milestone

1. Verify and publish every file URL, checksum, size and license in the manifest.
2. Add resumable `.part` HTTP downloads and atomic installation.
3. Wrap Ollama pulls in the common progress-event system.
4. Pre-cache faster-whisper and initialize OCR.
5. Add smoke tests and calibration.
6. Add start/cancel/retry endpoints and the Tauri first-run wizard.

Never replace null URLs or checksums with guessed values. Automatic provisioning must fail closed until artifact integrity can be verified.
