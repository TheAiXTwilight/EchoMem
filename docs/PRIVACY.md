# Privacy and data handling

EchoMem is local-first: model requests target the local Ollama daemon and no cloud AI SDK is included.

## Ingestion rule

```text
application/title block rules
→ local OCR
→ deterministic secret and PII checks
→ optional semantic sensitivity check
→ factual caption
→ final deterministic check
→ embedding and encrypted storage
```

The system must discard a frame before embedding/storage when it detects passwords, OTP/MFA codes, PIN/CVV/card information, banking sessions, API keys, bearer tokens, private keys, recovery phrases, incognito/private browsing, or configured private applications.

A required privacy component that errors or returns an uncertain verdict fails closed. Temporary files belonging to rejected frames must be deleted.

## Data at rest

Configured frames and text use AES-256-GCM envelopes. The vault key must not be logged or committed. SQLite/LanceDB data, screenshots, audio and model weights are excluded by `.gitignore`.

## Logs

Never log OCR text, prompts containing secrets, full captions from rejected frames, audio content, encryption keys or passwords. Log only category/reason and non-sensitive operational metrics.

## User controls required for release

- Pause/resume capture
- Per-application and title exclusions
- Memory list and evidence display
- Individual deletion and full wipe
- Vault lock/unlock
- Current profile/model health
- Clear indication when Protected mode pauses semantic processing

## Validation

Privacy recall is more important than precision. Test passwords, OTPs, payment details, terminal secrets, private messages, authentication pages and adversarial formatting. A single leaked secret is a release-blocking defect.