# Testing

## Static/build checks

```bash
python -m compileall -q backend scripts
npm --prefix frontend ci
npm --prefix frontend run build
```

## Integration checks

```bash
python scripts/preflight.py
python scripts/verify_stack.py
```

Tests must mock system metrics for:

- 4 GB Windows/macOS/Linux → Lite
- 6 GB → Balanced
- 8 GB and above → Performance ceiling
- Elevated pressure → Conservative
- Critical pressure → Protected and heavy-model unload
- Sustained recovery → Normal
- Manual profile selection and persistence

## Product corpus

Use 150–300 representative screenshots, including sensitive examples. Measure caption entity recall, visible-text recall, hallucinated text, privacy false negatives, latency and peak RAM.

Retrieval metrics: Recall@1, Recall@5, MRR, exact identifier/file/URL retrieval and temporal accuracy. Answers must be supported by displayed evidence and abstain when evidence is weak.

Voice evaluation should contain 100–200 Indian-English utterances, product names, file names, noise, silence and partial speech. Measure WER, command success and latency.

Wake-word evaluation must report false positives per hour, false rejection rate and latency on intended users and devices.

## Device matrix

Test real 4 GB, 6 GB and 8 GB hardware across supported operating systems. Record OS version, architecture, runtime/backend versions, model hashes, available memory, peak process RSS, memory pressure, swap/pagefile delta, cold/warm latency and system responsiveness.

Do not treat successful execution under heavy swapping as a profile pass.

