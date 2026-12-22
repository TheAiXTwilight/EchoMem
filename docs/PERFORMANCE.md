# Performance policy

EchoMem supports three product profiles, not arbitrary model scaling.

| Profile | Target | Qwen | Context | Background strategy |
|---|---:|---|---:|---|
| Lite | 4 GB | 0.8B on demand | 2048 | OCR/extractive-first, no passive VLM |
| Balanced | 6 GB | 2B Q4_K_M | 3072 | Sequential inference, short residency |
| Performance | 8 GB | 2B Q4_K_M | 4096 | Controlled caching, bounded queue |

Values are starting policies and must be adjusted only from measured target-device results.

## Runtime states

- Normal uses profile settings.
- Conservative uses zero VLM keep-alive, one-item queues, lower resolution/context and slower capture.
- Protected unloads heavy models, disables passive VLM, retains OCR/search and uses extractive answers.

Downgrade follows sustained pressure. Recovery requires sustained normal pressure so models do not repeatedly load and unload.

## OS metrics

- macOS: memory pressure, compression, swap and available memory
- Windows: available physical memory, commit pressure, pagefile/hard-fault trend and working set
- Linux: `MemAvailable`, swap, PSI where available and cgroup limits

Installed RAM alone never guarantees a profile can remain in Normal state.

## Required benchmark fields

Record profile, OS/build, architecture, CPU, acceleration actually used, model tags/hashes, context, image width, baseline available memory, peak RSS, swap delta, model load time, OCR/VLM/embedding latency, capture-to-store latency, STT/TTS latency and query latency.

A run fails if it finishes through sustained heavy swapping, causes critical pressure, loses privacy checks or makes the desktop unresponsive.

## Command

The benchmark script should be invoked per profile:

```bash
python scripts/benchmark.py --profile lite --runs 20 --out benchmark-results/lite
python scripts/benchmark.py --profile balanced --runs 20 --out benchmark-results/balanced
python scripts/benchmark.py --profile performance --runs 20 --out benchmark-results/performance
```
