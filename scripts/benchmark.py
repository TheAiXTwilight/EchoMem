#!/usr/bin/env python3
"""EchoMem benchmark harness — measures the pipeline and writes paper-ready tables.

Run it on the DEMO MACHINE (not inside a debugger, not with --reload):
    python scripts/benchmark.py --runs 20 --out paper/results

Produces:
    paper/results.json     raw per-run samples
    paper/results.md       Markdown table for the README
    paper/results.tex      LaTeX table you can \\input straight into the paper

Why this exists: your verification run and your paper's results section are the
same measurement. Do it once, properly, with no debugger attached.

NOTE: every number here is measured on real local hardware with real local
models. Never run this with ECHOMEM_OFFLINE_DEMO_MODE=true — the fallback
engines are fast and meaningless, and publishing those numbers would be
dishonest.
"""

from __future__ import annotations

import argparse
import io
import json
import platform
import statistics
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

# --------------------------------------------------------------------- config
BASE_DEFAULT = "http://127.0.0.1:8000"
STAGES = ("stt", "embed", "search", "llm", "tts", "ingest")


# ----------------------------------------------------------------- utilities
def request(method: str, url: str, payload: dict | None = None, timeout: float = 300.0):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        url, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            try:
                return resp.status, json.loads(raw)
            except ValueError:
                return resp.status, raw
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, raw.decode(errors="replace")[:200]


def multipart(url: str, filename: str, content: bytes, extra: dict[str, str]):
    boundary = f"----echomembench{uuid.uuid4().hex}"
    body = bytearray()
    body += f"--{boundary}\r\n".encode()
    body += f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'.encode()
    body += b"Content-Type: application/octet-stream\r\n\r\n"
    body += content + b"\r\n"
    for key, value in extra.items():
        body += f"--{boundary}\r\n".encode()
        body += f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode()
        body += f"{value}\r\n".encode()
    body += f"--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        url,
        data=bytes(body),
        method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    with urllib.request.urlopen(req, timeout=300) as resp:
        return resp.status, json.loads(resp.read().decode() or "{}")


def png_bytes(seed: int) -> bytes:
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (1280, 720), (24, 26, 32))
    draw = ImageDraw.Draw(image)
    for index in range(6):
        y = 60 + index * 90
        draw.rectangle([60, y, 60 + (seed * 37 + index * 120) % 900 + 120, y + 60], fill=(38, 42, 52))
    draw.rectangle([40, 40, 1240, 680], outline=(245, 158, 46), width=3)
    draw.text((70, 20), f"EchoMem benchmark frame {seed}", fill=(255, 215, 138))
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def wav_bytes(seconds: float = 2.0, rate: int = 16000) -> bytes:
    import math
    import struct

    frames = int(seconds * rate)
    samples = bytearray()
    for index in range(frames):
        value = int(12000 * math.sin(2 * math.pi * 220 * index / rate) * math.exp(-index / (rate * 2)))
        samples += struct.pack("<h", value)
    buffer = io.BytesIO()
    import wave

    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(bytes(samples))
    return buffer.getvalue()


def process_rss_mb() -> float | None:
    """Resident memory of the backend process, if we can see it."""
    try:
        import psutil  # type: ignore

        for proc in psutil.process_iter(["name", "cmdline", "memory_info"]):
            cmd = " ".join(proc.info.get("cmdline") or [])
            if "uvicorn" in cmd and "backend.main" in cmd:
                return round(proc.info["memory_info"].rss / 1_048_576, 1)
    except Exception:
        pass
    try:  # Linux fallback
        for path in Path("/proc").glob("*/cmdline"):
            try:
                if "backend.main" in path.read_text(errors="ignore"):
                    status = (path.parent / "status").read_text(errors="ignore")
                    for line in status.splitlines():
                        if line.startswith("VmRSS:"):
                            return round(int(line.split()[1]) / 1024, 1)
            except Exception:
                continue
    except Exception:
        pass
    return None


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(round((pct / 100.0) * (len(ordered) - 1))))
    return ordered[index]


# ------------------------------------------------------------------ benchmark
def run_once(base: str, seed: int, sample: dict[str, float]) -> None:
    # ingest: caption + embed + store
    status, payload = multipart(
        f"{base}/api/capture/frame",
        f"bench{seed}.png",
        png_bytes(seed),
        {"app": "Code", "title": f"bench-{seed}.tsx — echomem", "store_frame": "true"},
    )
    if status == 200 and payload.get("latency_ms"):
        sample["ingest"] = payload["latency_ms"] / 1000.0

    # retrieval: embed query + vector search (reported separately by the API)
    status, payload = request(
        "POST", f"{base}/api/memory/search", {"query": f"what did I edit in bench-{seed}?", "top_k": 5}
    )
    if status == 200:
        sample["search"] = (payload.get("latency_ms") or 0) / 1000.0

    # full grounded answer: retrieval + Qwen3.5 generation
    status, payload = request(
        "POST", f"{base}/api/chat", {"message": f"what did I edit in bench-{seed}?", "top_k": 5}
    )
    if status == 200:
        sample["llm"] = (payload.get("latency_ms") or 0) / 1000.0

    # tts
    status, payload = request("POST", f"{base}/api/tts", {"text": "Benchmark utterance for EchoMem."})
    if status == 200:
        sample["tts"] = float(payload.get("duration_s") or 0.0)

    # stt (only every 5th run — it is the slowest and least variable)
    if seed % 5 == 0:
        status, payload = multipart(f"{base}/api/stt", "bench.wav", wav_bytes(), {"language": "en"})
        if status == 200 and payload.get("latency_s"):
            sample["stt"] = float(payload["latency_s"])


def collect(base: str, runs: int) -> dict[str, Any]:
    samples: dict[str, list[float]] = {stage: [] for stage in STAGES}
    print(f"\nRunning {runs} iterations against {base}\n" + "-" * 58)
    for index in range(1, runs + 1):
        sample: dict[str, float] = {}
        started = time.perf_counter()
        try:
            run_once(base, index, sample)
        except Exception as exc:
            print(f"  run {index:>3}: FAILED ({type(exc).__name__}: {exc})")
            continue
        for stage, value in sample.items():
            samples[stage].append(value)
        print(f"  run {index:>3}: " + "  ".join(f"{k}={v:.2f}s" for k, v in sample.items()))
        _ = started

    summary: dict[str, Any] = {}
    for stage, values in samples.items():
        if not values:
            summary[stage] = None
            continue
        warm = values[1:] if len(values) > 2 else values
        summary[stage] = {
            "n": len(values),
            "cold_s": round(values[0], 3),
            "mean_s": round(statistics.mean(warm), 3),
            "median_s": round(statistics.median(warm), 3),
            "p95_s": round(percentile(warm, 95), 3),
            "min_s": round(min(warm), 3),
            "max_s": round(max(warm), 3),
        }
    return summary


def emit(base: str, runs: int, summary: dict[str, Any], out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    meta = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "machine": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python": platform.python_version(),
        },
        "base_url": base,
        "runs": runs,
        "backend_rss_mb": process_rss_mb(),
    }
    _, models = request("GET", f"{base}/api/models/status")
    _, index = request("GET", f"{base}/api/memory/stats")
    meta["engines"] = {
        name: info.get("mode") for name, info in (models or {}).get("components", {}).items()
    }
    meta["index_rows"] = (index or {}).get("vector_rows")

    demo_mode = bool((models or {}).get("demo_mode"))
    if demo_mode or any(m == "fallback" for m in meta["engines"].values()):
        print("\n" + "!" * 58)
        print("WARNING: fallback engines detected. These numbers are NOT")
        print("publishable — rerun with ECHOMEM_OFFLINE_DEMO_MODE=false and")
        print("all real models loaded.")
        print("!" * 58)
        meta["publishable"] = False
    else:
        meta["publishable"] = True

    (out.with_suffix(".json")).write_text(
        json.dumps({"meta": meta, "stages": summary}, indent=2), encoding="utf-8"
    )

    labels = {
        "stt": "Wake \\textrightarrow STT (faster-whisper base.en INT8)",
        "embed": "Query embedding (nomic-embed-text v1.5)",
        "search": "Vector search (LanceDB, flat index)",
        "llm": "Grounded answer (Qwen3.5, 8k ctx)",
        "tts": "Speech synthesis (Kokoro-82M)",
        "ingest": "Frame ingest (caption+embed+store)",
    }

    lines = ["| Stage | Cold (s) | Warm mean (s) | p95 (s) | n |", "|---|---:|---:|---:|---:|"]
    for stage in STAGES:
        data = summary.get(stage)
        if not data:
            continue
        lines.append(
            f"| {labels[stage]} | {data['cold_s']:.2f} | {data['mean_s']:.2f} | "
            f"{data['p95_s']:.2f} | {data['n']} |"
        )
    (out.with_suffix(".md")).write_text(
        "# EchoMem — measured performance\n\n"
        + "\n".join(lines)
        + f"\n\nBackend RSS: {meta['backend_rss_mb']} MB · "
        f"Index rows: {meta['index_rows']} · {meta['machine']['system']} {meta['machine']['machine']}\n",
        encoding="utf-8",
    )

    tex = [
        "% Auto-generated by scripts/benchmark.py — do not hand-edit.",
        "\\begin{table}[htbp]",
        "\\centering",
        "\\caption{EchoMem end-to-end latency on the target laptop (local inference, CPU only).}",
        "\\label{tab:latency}",
        "\\begin{tabular}{lrrr}",
        "\\toprule",
        "Stage & Cold (s) & Warm (s) & p95 (s) \\\\",
        "\\midrule",
    ]
    for stage in STAGES:
        data = summary.get(stage)
        if not data:
            continue
        tex.append(
            f"{labels[stage]} & {data['cold_s']:.2f} & {data['mean_s']:.2f} & {data['p95_s']:.2f} \\\\"
        )
    tex += [
        "\\bottomrule",
        "\\end{tabular}",
        "\\end{table}",
        "",
        f"% Backend RSS: {meta['backend_rss_mb']} MB, index rows: {meta['index_rows']}, "
        f"{meta['machine']['system']} {meta['machine']['machine']}",
        "",
    ]
    (out.with_suffix(".tex")).write_text("\n".join(tex), encoding="utf-8")

    print("-" * 58)
    print("\n".join(lines))
    print(f"\nBackend RSS: {meta['backend_rss_mb']} MB · index rows: {meta['index_rows']}")
    print(f"Wrote {out.with_suffix('.json')}, {out.with_suffix('.md')}, {out.with_suffix('.tex')}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default=BASE_DEFAULT)
    parser.add_argument("--runs", type=int, default=15)
    parser.add_argument("--out", default="benchmark-results/run")
    parser.add_argument(
        "--profile", choices=["auto", "lite", "balanced", "performance"],
        default="auto", help="profile to activate before measurement",
    )
    args = parser.parse_args()

    status, _ = request("GET", f"{args.base}/api/health")
    if status != 200:
        print(f"backend not reachable at {args.base}")
        return 1

    profile_status, profile_body = request(
        "PUT", f"{args.base}/api/system/profile", {"mode": args.profile}
    )
    if profile_status != 200:
        print(f"could not activate profile {args.profile}: {profile_body}")
        return 2
    summary = collect(args.base, args.runs)
    summary["profile"] = profile_body
    emit(args.base, args.runs, summary, Path(args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())




