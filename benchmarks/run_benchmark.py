#!/usr/bin/env python3
"""Automatic, local-only EchoMem performance benchmark."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import platform
import re
import signal
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import httpx
import psutil


ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "benchmarks" / "cases.json"
RESULT_ROOT = ROOT / "benchmark-results"

BASE_URL = "http://127.0.0.1:8000"
HEALTH_URL = f"{BASE_URL}/api/health"

STOPWORDS = {
    "about", "after", "again", "also", "and", "are", "because",
    "been", "before", "being", "between", "but", "can", "could",
    "did", "does", "for", "from", "had", "has", "have", "into",
    "its", "more", "most", "not", "of", "on", "or", "other",
    "our", "out", "that", "the", "their", "then", "there",
    "these", "they", "this", "those", "through", "to", "using",
    "was", "were", "what", "when", "where", "which", "while",
    "with", "would", "you", "your",
}

TEXT_FIELDS = (
    "caption", "text", "summary", "content", "description",
    "ocr_text", "answer", "app", "title",
)

ID_FIELDS = (
    "id", "memory_id", "event_id", "record_id", "uuid",
)


@dataclass
class Sample:
    case_id: str
    success: bool
    recall_at_5_hit: bool
    source_count: int
    end_to_end_ms: float
    first_token_ms: float | None
    output_tokens: int
    tokens_per_second: float | None
    peak_memory_mb: float
    swap_increase_mb: float
    engine: str | None
    mode: str | None
    generative: bool
    token_event_count: int
    eval_count: int | None
    eval_duration_ns: int | None
    error: str | None = None


@dataclass
class ResourceSampler:
    stop_event: threading.Event = field(
        default_factory=threading.Event
    )
    peak_memory_bytes: int = 0
    peak_swap_bytes: int = 0
    initial_swap_bytes: int = 0
    thread: threading.Thread | None = None

    def start(self) -> None:
        self.initial_swap_bytes = psutil.swap_memory().used
        self.peak_swap_bytes = self.initial_swap_bytes
        self.thread = threading.Thread(
            target=self._run,
            daemon=True,
        )
        self.thread.start()

    def stop(self) -> tuple[float, float]:
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=3)

        return (
            self.peak_memory_bytes / (1024 * 1024),
            max(
                0,
                self.peak_swap_bytes - self.initial_swap_bytes,
            ) / (1024 * 1024),
        )

    def _run(self) -> None:
        while not self.stop_event.is_set():
            total = 0

            for process in matching_processes():
                try:
                    total += process.memory_info().rss
                except (
                    psutil.AccessDenied,
                    psutil.NoSuchProcess,
                    psutil.ZombieProcess,
                ):
                    continue

            self.peak_memory_bytes = max(
                self.peak_memory_bytes,
                total,
            )
            self.peak_swap_bytes = max(
                self.peak_swap_bytes,
                psutil.swap_memory().used,
            )
            self.stop_event.wait(0.10)


def process_text(process: psutil.Process) -> str:
    try:
        command = " ".join(process.cmdline())
        return (
            f"{process.name()} {command}"
        ).lower()
    except (
        psutil.AccessDenied,
        psutil.NoSuchProcess,
        psutil.ZombieProcess,
    ):
        return ""


def matching_processes() -> list[psutil.Process]:
    matches: dict[int, psutil.Process] = {}

    markers = (
        "backend.main:app",
        "ollama serve",
        "ollama runner",
        "echomem-overlay",
        "echomem overlay",
        "tauri dev",
        "vite",
    )

    for process in psutil.process_iter():
        text = process_text(process)

        if not any(marker in text for marker in markers):
            continue

        matches[process.pid] = process

        try:
            for child in process.children(recursive=True):
                matches[child.pid] = child
        except (
            psutil.AccessDenied,
            psutil.NoSuchProcess,
        ):
            pass

    matches.pop(os.getpid(), None)
    return list(matches.values())


def url_ready(url: str) -> bool:
    try:
        with urllib.request.urlopen(
            url,
            timeout=1.5,
        ) as response:
            payload = json.load(response)
        return payload.get("ok") is True
    except Exception:
        return False


def start_stack() -> subprocess.Popen[bytes]:
    python = (
        ROOT / ".venv" / "Scripts" / "python.exe"
        if os.name == "nt"
        else ROOT / ".venv" / "bin" / "python"
    )

    if not python.is_file():
        raise RuntimeError("EchoMem virtual environment is missing")

    command = [
        str(python),
        str(ROOT / "scripts" / "run_all.py"),
    ]

    options: dict[str, Any] = {}

    if os.name == "nt":
        options["creationflags"] = (
            subprocess.CREATE_NEW_PROCESS_GROUP
        )
    else:
        options["start_new_session"] = True

    log_path = RESULT_ROOT / "managed-stack.log"
    log_handle = log_path.open("ab", buffering=0)

    process = subprocess.Popen(
        command,
        cwd=ROOT,
        stdout=log_handle,
        stderr=subprocess.STDOUT,
        **options,
    )
    setattr(process, "_echomem_log_handle", log_handle)
    return process


def stop_stack(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is None:
        try:
            if os.name == "nt":
                subprocess.run(
                    [
                        "taskkill", "/PID", str(process.pid),
                        "/T", "/F",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
            else:
                os.killpg(process.pid, signal.SIGTERM)
        except OSError:
            pass

        try:
            process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            process.kill()

    handle = getattr(
        process,
        "_echomem_log_handle",
        None,
    )
    if handle is not None:
        handle.close()


def wait_for_stack(
    process: subprocess.Popen[bytes] | None,
    timeout: float = 120,
) -> None:
    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:
        if url_ready(HEALTH_URL):
            return

        if process is not None and process.poll() is not None:
            raise RuntimeError(
                f"managed stack exited with {process.returncode}"
            )

        time.sleep(0.5)

    raise RuntimeError("EchoMem backend did not become ready")


def flatten_text(value: Any) -> str:
    pieces: list[str] = []

    def visit(item: Any, key: str = "") -> None:
        if isinstance(item, dict):
            for child_key, child in item.items():
                visit(child, str(child_key))
        elif isinstance(item, list):
            for child in item:
                visit(child, key)
        elif (
            isinstance(item, str)
            and key.lower() in TEXT_FIELDS
        ):
            pieces.append(item)

    visit(value)
    return " ".join(pieces)


def record_id(record: dict[str, Any]) -> str | None:
    for field in ID_FIELDS:
        value = record.get(field)
        if value not in (None, ""):
            return str(value)
    return None


def derive_query(text: str) -> str | None:
    words = re.findall(
        r"[A-Za-z0-9][A-Za-z0-9_.-]{3,}",
        text.lower(),
    )

    candidates = sorted(
        {
            word
            for word in words
            if word not in STOPWORDS
            and not word.isdigit()
        },
        key=lambda value: (
            -len(value),
            value,
        ),
    )

    if len(candidates) < 3:
        return None

    return " ".join(candidates[:8])


def extract_records(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [
            item
            for item in payload
            if isinstance(item, dict)
        ]

    if isinstance(payload, dict):
        for key in (
            "memories", "items", "results", "hits", "data",
        ):
            value = payload.get(key)
            if isinstance(value, list):
                return [
                    item
                    for item in value
                    if isinstance(item, dict)
                ]

    return []


def require_runtime_ready(
    client: httpx.Client,
) -> None:
    """Refuse to benchmark a locked, degraded, or incomplete runtime."""
    health_response = client.get("/api/health")
    health_response.raise_for_status()
    health = health_response.json()

    status_response = client.get("/api/status")
    status_response.raise_for_status()
    status = status_response.json()

    vault_response = client.get("/api/unlock/status")
    vault_response.raise_for_status()
    vault = vault_response.json()

    models_response = client.get("/api/models/status")
    models_response.raise_for_status()
    models = models_response.json()

    memory_response = client.get(
        "/api/memory",
        params={"limit": 1, "offset": 0},
    )
    memory_response.raise_for_status()
    memory_payload = memory_response.json()

    # The list endpoint's ``count`` is the number returned on this page,
    # not the total number of stored memories. Use the privacy-safe stats
    # endpoint for the actual total.
    stats_response = client.get(
        "/api/memory/stats"
    )
    stats_response.raise_for_status()
    memory_stats = stats_response.json()

    memory_count = int(
        memory_stats.get(
            "total",
            memory_stats.get(
                "stored",
                len(
                    memory_payload.get(
                        "memories",
                        [],
                    )
                ),
            ),
        )
    )

    vault_required = bool(
        vault.get("required", False)
    )
    vault_unlocked = bool(
        vault.get("unlocked", False)
    )

    ollama = status.get("ollama", {})
    ollama_reachable = bool(
        ollama.get("reachable", False)
    )

    components = models.get(
        "components",
        {},
    )

    required_components = (
        "embed",
        "vlm",
    )

    component_checks: dict[str, bool] = {}

    for name in required_components:
        component = components.get(name)

        component_checks[name] = bool(
            isinstance(component, dict)
            and component.get("available") is True
        )

    assistant = status.get(
        "assistant",
        {},
    )
    assistant_running = bool(
        assistant.get("running", False)
    )

    checks = {
        "health_ok": (
            health.get("ok") is True
        ),
        "service_status_ok": (
            status.get("ok") is True
        ),
        "ollama_reachable": ollama_reachable,
        "vault_unlocked": (
            not vault_required
            or vault_unlocked
        ),
        "assistant_running": assistant_running,
        "memories_available": (
            memory_count > 0
        ),
        "embedding_model_available": (
            component_checks["embed"]
        ),
        "answer_model_available": (
            component_checks["vlm"]
        ),
    }

    print("RUNTIME BENCHMARK PREFLIGHT")

    for name, passed in checks.items():
        print(f"  {name}: {passed}")

    print(
        "  memory_count_visible:",
        memory_count,
    )
    print(
        "  vault_required:",
        vault_required,
    )
    print(
        "  vault_unlocked:",
        vault_unlocked,
    )

    failed = [
        name
        for name, passed in checks.items()
        if not passed
    ]

    if failed:
        print(
            "RUNTIME_BENCHMARK_PREFLIGHT: FAIL"
        )
        print(
            "failed_preconditions:",
            ",".join(failed),
        )
        print()
        print(
            "Start EchoMem, unlock the vault in the UI, "
            "wait for models to become ready, and run "
            "the benchmark again with --no-manage-stack."
        )
        raise RuntimeError(
            "runtime benchmark preconditions failed"
        )

    print(
        "RUNTIME_BENCHMARK_PREFLIGHT: PASS"
    )


def automatic_cases(
    client: httpx.Client,
    count: int,
    pool_size: int,
) -> list[dict[str, str]]:
    """Build private cases from public app/day/title metadata.

    EchoMem intentionally excludes internal IDs and encrypted storage fields
    from public responses. Visible titles are permitted evidence. They are used
    only in memory while generating and scoring cases; questions and expected
    metadata are never exported.
    """
    response = client.get(
        "/api/memory",
        params={
            "limit": pool_size,
            "offset": 0,
        },
    )
    response.raise_for_status()

    records = extract_records(
        response.json()
    )
    cases: list[dict[str, str]] = []
    used_groups: set[
        tuple[str, str, str]
    ] = set()

    for record in records:
        app = " ".join(
            str(
                record.get("app", "")
            ).split()
        )
        day = " ".join(
            str(
                record.get("day", "")
            ).split()
        )
        title = " ".join(
            str(
                record.get("title", "")
            ).split()
        )

        if not app or not day:
            continue

        normalized_group = (
            app.casefold(),
            day.casefold(),
            title.casefold(),
        )

        if normalized_group in used_groups:
            continue

        used_groups.add(
            normalized_group
        )

        if title:
            query = (
                "Using retrieved evidence for the visible item "
                f'titled "{title}", provide a detailed grounded '
                "description of its content. Do not answer with "
                "metadata only."
            )
        else:
            query = (
                "Using retrieved evidence from "
                f"{app}, provide a detailed grounded description "
                "of the visible content. Do not answer with "
                "metadata only."
            )

        case_hash = hashlib.sha256(
            "|".join(
                normalized_group
            ).encode("utf-8")
        ).hexdigest()[:12]

        cases.append({
            "case_id": f"auto-{case_hash}",
            "query": query,
            "expected_app": app,
            "expected_day": day,
            "expected_title": title,
        })

        if len(cases) >= count:
            break

    if len(cases) < count:
        raise RuntimeError(
            f"only {len(cases)} unique "
            f"application/day/title groups were available; "
            f"{count} are required"
        )

    return cases


def source_ids(sources: Iterable[Any]) -> set[str]:
    identifiers: set[str] = set()

    for source in sources:
        if not isinstance(source, dict):
            continue
        identifier = record_id(source)
        if identifier:
            identifiers.add(identifier)

    return identifiers


def percentile(values: list[float], value: float) -> float | None:
    if not values:
        return None

    ordered = sorted(values)

    if len(ordered) == 1:
        return ordered[0]

    position = (len(ordered) - 1) * value
    lower = math.floor(position)
    upper = math.ceil(position)

    if lower == upper:
        return ordered[lower]

    fraction = position - lower
    return (
        ordered[lower] * (1.0 - fraction)
        + ordered[upper] * fraction
    )


def run_case(
    client: httpx.Client,
    case: dict[str, str],
    top_k: int,
    timeout: float,
) -> Sample:
    """Run one case and retain only content-free performance metadata."""
    sampler = ResourceSampler()
    sampler.start()

    started = time.perf_counter()
    first_token_at: float | None = None
    last_token_at: float | None = None
    token_event_count = 0
    token_text: list[str] = []
    sources: list[dict[str, Any]] = []
    done_payload: dict[str, Any] = {}
    error: str | None = None

    try:
        with client.stream(
            "POST",
            "/api/chat/stream",
            json={
                "message": case["query"],
                "top_k": top_k,
                "history": [],
                "speak": False,
                "stream": True,
            },
            headers={
                "Accept": "text/event-stream",
                "Accept-Encoding": "identity",
            },
            timeout=timeout,
        ) as response:
            response.raise_for_status()

            event_name = ""
            data_lines: list[str] = []

            def process_event() -> None:
                nonlocal first_token_at
                nonlocal last_token_at
                nonlocal token_event_count
                nonlocal error
                nonlocal sources
                nonlocal done_payload

                if not event_name or not data_lines:
                    return

                try:
                    payload = json.loads(
                        "\n".join(data_lines)
                    )
                except json.JSONDecodeError:
                    error = "invalid_sse_json"
                    return

                if not isinstance(payload, dict):
                    error = "invalid_sse_payload"
                    return

                if event_name == "sources":
                    value = payload.get(
                        "sources",
                        [],
                    )

                    if isinstance(value, list):
                        sources = [
                            item
                            for item in value
                            if isinstance(
                                item,
                                dict,
                            )
                        ]

                elif event_name == "token":
                    text = str(
                        payload.get(
                            "text",
                            "",
                        )
                    )

                    if text:
                        arrived = time.perf_counter()

                        if first_token_at is None:
                            first_token_at = arrived

                        last_token_at = arrived
                        token_event_count += 1
                        token_text.append(text)

                elif event_name == "done":
                    done_payload = payload

                elif event_name == "error":
                    error = "stream_engine_error"

            for line in response.iter_lines():
                if line == "":
                    process_event()
                    event_name = ""
                    data_lines = []
                elif line.startswith("event:"):
                    event_name = line[6:].strip()
                elif line.startswith("data:"):
                    data_lines.append(
                        line[5:].lstrip()
                    )

            process_event()

    except httpx.TimeoutException:
        error = "timeout"
    except httpx.HTTPStatusError as exc:
        error = (
            f"http_{exc.response.status_code}"
        )
    except Exception as exc:
        error = type(exc).__name__

    finished = time.perf_counter()
    peak_memory, swap_increase = sampler.stop()

    answer = str(
        done_payload.get(
            "answer",
            "".join(token_text),
        )
    ).strip()

    engine_value = done_payload.get(
        "engine"
    )
    mode_value = done_payload.get(
        "mode"
    )

    engine = (
        str(engine_value)
        if engine_value is not None
        else None
    )
    mode = (
        str(mode_value)
        if mode_value is not None
        else None
    )

    raw_eval_count = done_payload.get(
        "eval_count"
    )
    raw_eval_duration = done_payload.get(
        "eval_duration_ns"
    )

    eval_count = (
        raw_eval_count
        if isinstance(
            raw_eval_count,
            int,
        )
        and raw_eval_count > 0
        else None
    )
    eval_duration_ns = (
        raw_eval_duration
        if isinstance(
            raw_eval_duration,
            int,
        )
        and raw_eval_duration > 0
        else None
    )

    # A case is generative only when exact Ollama tokenizer counters reached
    # the final SSE event. Deterministic and extractive one-event answers are
    # intentionally excluded from TTFT and output-throughput statistics.
    generative = (
        engine == "qwen3.5"
        and eval_count is not None
        and eval_duration_ns is not None
        and first_token_at is not None
        and last_token_at is not None
        and token_event_count > 1
    )

    output_tokens = (
        eval_count
        if generative
        and eval_count is not None
        else len(
            re.findall(
                r"\S+",
                answer,
            )
        )
    )

    tokens_per_second = (
        eval_count
        / (
            eval_duration_ns
            / 1_000_000_000
        )
        if generative
        and eval_count is not None
        and eval_duration_ns is not None
        else None
    )

    expected_app = case[
        "expected_app"
    ].casefold()
    expected_day = case[
        "expected_day"
    ].casefold()
    expected_title = case.get(
        "expected_title",
        "",
    ).casefold()

    def source_matches(
        source: dict[str, Any],
    ) -> bool:
        source_app = " ".join(
            str(
                source.get("app", "")
            ).split()
        ).casefold()
        source_day = " ".join(
            str(
                source.get("day", "")
            ).split()
        ).casefold()
        source_title = " ".join(
            str(
                source.get("title", "")
            ).split()
        ).casefold()

        if (
            source_app != expected_app
            or source_day != expected_day
        ):
            return False

        return (
            not expected_title
            or source_title
            == expected_title
        )

    recall_hit = any(
        source_matches(source)
        for source in sources[:5]
        if isinstance(source, dict)
    )

    success = (
        error is None
        and bool(answer)
        and first_token_at is not None
        and bool(done_payload)
    )

    return Sample(
        case_id=case["case_id"],
        success=success,
        recall_at_5_hit=recall_hit,
        source_count=len(sources),
        end_to_end_ms=(
            finished - started
        ) * 1000.0,
        first_token_ms=(
            (
                first_token_at
                - started
            )
            * 1000.0
            if generative
            and first_token_at is not None
            else None
        ),
        output_tokens=output_tokens,
        tokens_per_second=(
            tokens_per_second
        ),
        peak_memory_mb=peak_memory,
        swap_increase_mb=swap_increase,
        engine=engine,
        mode=mode,
        generative=generative,
        token_event_count=(
            token_event_count
        ),
        eval_count=eval_count,
        eval_duration_ns=(
            eval_duration_ns
        ),
        error=error,
    )

def sample_dict(
    sample: Sample,
) -> dict[str, Any]:
    """Export only hashed IDs and numeric/content-free observations."""
    return {
        "case_id": sample.case_id,
        "success": sample.success,
        "recall_at_5_hit": (
            sample.recall_at_5_hit
        ),
        "source_count": (
            sample.source_count
        ),
        "engine": sample.engine,
        "mode": sample.mode,
        "generative": sample.generative,
        "token_event_count": (
            sample.token_event_count
        ),
        "end_to_end_ms": round(
            sample.end_to_end_ms,
            3,
        ),
        "first_token_ms": (
            round(
                sample.first_token_ms,
                3,
            )
            if sample.first_token_ms
            is not None
            else None
        ),
        "output_tokens": (
            sample.output_tokens
        ),
        "eval_count": sample.eval_count,
        "eval_duration_ns": (
            sample.eval_duration_ns
        ),
        "tokens_per_second": (
            round(
                sample.tokens_per_second,
                3,
            )
            if sample.tokens_per_second
            is not None
            else None
        ),
        "peak_memory_mb": round(
            sample.peak_memory_mb,
            3,
        ),
        "swap_increase_mb": round(
            sample.swap_increase_mb,
            3,
        ),
        "error": sample.error,
    }

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--no-manage-stack",
        action="store_true",
        help="Require an already-running EchoMem stack.",
    )
    parser.add_argument(
        "--profile",
        default="auto",
        help="Label recorded in benchmark output.",
    )
    args = parser.parse_args()

    configuration = json.loads(
        CONFIG_PATH.read_text(
            encoding="utf-8",
            errors="strict",
        )
    )

    if configuration.get("mode") != "automatic_local":
        raise RuntimeError(
            "benchmarks/cases.json is not in automatic_local mode"
        )

    RESULT_ROOT.mkdir(
        parents=True,
        exist_ok=True,
    )

    managed_stack: subprocess.Popen[bytes] | None = None

    try:
        if not url_ready(HEALTH_URL):
            if args.no_manage_stack:
                raise RuntimeError("EchoMem stack is not running")
            managed_stack = start_stack()

        wait_for_stack(managed_stack)

        case_count = int(configuration.get("case_count", 5))
        pool_size = int(configuration.get("candidate_pool", 50))
        top_k = int(configuration.get("top_k", 5))
        timeout = float(
            configuration.get("timeout_seconds", 120)
        )

        with httpx.Client(
            base_url=BASE_URL,
            timeout=timeout,
        ) as client:
            require_runtime_ready(client)

            cases = automatic_cases(
                client,
                case_count,
                pool_size,
            )

            samples = []

            for index, case in enumerate(cases, start=1):
                print(f"Running case {index}/{len(cases)}...")
                sample = run_case(
                    client,
                    case,
                    top_k,
                    timeout,
                )
                samples.append(sample)
                print(
                    f"  success={sample.success} "
                    f"recall_hit={sample.recall_at_5_hit} "
                    f"generative={sample.generative} "
                    f"engine={sample.engine} "
                    f"latency_ms={sample.end_to_end_ms:.1f}"
                )

        raw_path = RESULT_ROOT / "raw-samples.jsonl"
        summary_json = RESULT_ROOT / "summary.json"
        summary_csv = RESULT_ROOT / "summary.csv"

        with raw_path.open(
            "w",
            encoding="utf-8",
        ) as handle:
            for sample in samples:
                handle.write(
                    json.dumps(
                        sample_dict(sample),
                        sort_keys=True,
                    )
                    + "\n"
                )

        generative_samples = [
            sample
            for sample in samples
            if sample.generative
        ]
        deterministic_samples = [
            sample
            for sample in samples
            if not sample.generative
        ]

        end_to_end = [
            sample.end_to_end_ms
            for sample in samples
        ]
        first_token = [
            sample.first_token_ms
            for sample in generative_samples
            if sample.first_token_ms
            is not None
        ]
        throughput = [
            sample.tokens_per_second
            for sample in generative_samples
            if sample.tokens_per_second
            is not None
        ]

        success_rate = (
            100.0
            * sum(sample.success for sample in samples)
            / len(samples)
        )
        recall_at_5 = (
            100.0
            * sum(
                sample.recall_at_5_hit
                for sample in samples
            )
            / len(samples)
        )

        memory = psutil.virtual_memory()
        total_ram_gb = memory.total / (1024 ** 3)

        summary = {
            "platform": platform.system(),
            "architecture": platform.machine(),
            "python": platform.python_version(),
            "profile": args.profile,
            "detected_ram_gb": round(total_ram_gb, 2),
            "case_count": len(samples),
            "generative_case_count": len(
                generative_samples
            ),
            "deterministic_case_count": len(
                deterministic_samples
            ),
            "metrics": {
                "end_to_end_latency_ms": {
                    "p50": percentile(end_to_end, 0.50),
                    "p95": percentile(end_to_end, 0.95),
                },
                "time_to_first_token_ms": {
                    "p50": percentile(first_token, 0.50),
                    "p95": percentile(first_token, 0.95),
                },
                "peak_total_memory_mb": max(
                    sample.peak_memory_mb
                    for sample in samples
                ),
                "maximum_swap_increase_mb": max(
                    sample.swap_increase_mb
                    for sample in samples
                ),
                "tokens_per_second": {
                    "median": (
                        statistics.median(throughput)
                        if throughput else None
                    ),
                },
                "task_success_rate_percent": success_rate,
                "retrieval_recall_at_5_percent": recall_at_5,
            },
        }

        summary_json.write_text(
            json.dumps(
                summary,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )

        flat = {
            "platform": summary["platform"],
            "architecture": summary["architecture"],
            "profile": summary["profile"],
            "detected_ram_gb": summary["detected_ram_gb"],
            "case_count": summary["case_count"],
            "latency_p50_ms": summary["metrics"][
                "end_to_end_latency_ms"
            ]["p50"],
            "latency_p95_ms": summary["metrics"][
                "end_to_end_latency_ms"
            ]["p95"],
            "first_token_p50_ms": summary["metrics"][
                "time_to_first_token_ms"
            ]["p50"],
            "first_token_p95_ms": summary["metrics"][
                "time_to_first_token_ms"
            ]["p95"],
            "peak_memory_mb": summary["metrics"][
                "peak_total_memory_mb"
            ],
            "swap_increase_mb": summary["metrics"][
                "maximum_swap_increase_mb"
            ],
            "tokens_per_second": summary["metrics"][
                "tokens_per_second"
            ]["median"],
            "success_rate_percent": success_rate,
            "recall_at_5_percent": recall_at_5,
        }

        with summary_csv.open(
            "w",
            newline="",
            encoding="utf-8",
        ) as handle:
            writer = csv.DictWriter(
                handle,
                fieldnames=list(flat),
            )
            writer.writeheader()
            writer.writerow(flat)

        print()
        print(json.dumps(summary, indent=2))
        print()
        print("Results:")
        print(f"  {raw_path}")
        print(f"  {summary_json}")
        print(f"  {summary_csv}")

        return 0

    finally:
        if managed_stack is not None:
            stop_stack(managed_stack)


if __name__ == "__main__":
    raise SystemExit(main())
