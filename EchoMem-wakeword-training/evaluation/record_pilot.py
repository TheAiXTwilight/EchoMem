from __future__ import annotations

import csv
import hashlib
import json
import shutil
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

import numpy as np
import sounddevice as sd
import soundfile as sf


DEVICE_INDEX = 1
SAMPLE_RATE = 48000
CHANNELS = 1
DURATION_SECONDS = 3.0
COUNTDOWN_SECONDS = 3

MIN_SPEECH_RMS = 0.003
CLIP_PEAK_WARNING = 0.98


@dataclass(frozen=True)
class RecordingTask:
    category: str
    label: str
    prompt: str
    expected_target: bool
    silence: bool = False


@dataclass
class RecordingResult:
    file: str
    category: str
    label: str
    prompt: str
    expected_target: bool
    speaker_id: str
    microphone: str
    device_index: int
    sample_rate: int
    channels: int
    duration_seconds: float
    rms: float
    peak: float
    clipped_fraction: float
    sha256: str
    recorded_at: str
    accepted: bool
    notes: str


def tasks() -> list[RecordingTask]:
    planned: list[RecordingTask] = []

    for index in range(1, 6):
        planned.append(
            RecordingTask(
                category="positive",
                label=f"hey_echo_{index:03d}",
                prompt='Say: "Hey Echo"',
                expected_target=True,
            )
        )

    for index in range(1, 4):
        planned.append(
            RecordingTask(
                category="near_miss",
                label=f"hey_eco_{index:03d}",
                prompt='Say: "Hey Eco"',
                expected_target=False,
            )
        )

    for index in range(1, 4):
        planned.append(
            RecordingTask(
                category="near_miss",
                label=f"hey_gecko_{index:03d}",
                prompt='Say: "Hey Gecko"',
                expected_target=False,
            )
        )

    for index in range(1, 4):
        planned.append(
            RecordingTask(
                category="partial",
                label=f"hey_only_{index:03d}",
                prompt='Say only: "Hey"',
                expected_target=False,
            )
        )

    for index in range(1, 4):
        planned.append(
            RecordingTask(
                category="partial",
                label=f"echo_only_{index:03d}",
                prompt='Say only: "Echo"',
                expected_target=False,
            )
        )

    ordinary_prompts = [
        (
            "ordinary_sentence_001",
            "Today I worked on a local desktop application.",
        ),
        (
            "ordinary_sentence_002",
            "The project stores selected information for later search.",
        ),
        (
            "ordinary_sentence_003",
            "Further testing is required before general use.",
        ),
    ]

    for label, sentence in ordinary_prompts:
        planned.append(
            RecordingTask(
                category="ordinary_speech",
                label=label,
                prompt=f'Read: "{sentence}"',
                expected_target=False,
            )
        )

    planned.append(
        RecordingTask(
            category="silence",
            label="silence_001",
            prompt="Remain silent for the complete recording.",
            expected_target=False,
            silence=True,
        )
    )

    return planned


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()

    with path.open("rb") as handle:
        for chunk in iter(
            lambda: handle.read(1024 * 1024),
            b"",
        ):
            digest.update(chunk)

    return digest.hexdigest()


def metrics(audio: np.ndarray) -> tuple[float, float, float]:
    x = np.asarray(audio, dtype=np.float32).reshape(-1)

    if not len(x):
        return 0.0, 0.0, 0.0

    rms = float(np.sqrt(np.mean(np.square(x))))
    peak = float(np.max(np.abs(x)))
    clipped_fraction = float(
        np.mean(np.abs(x) >= CLIP_PEAK_WARNING)
    )

    return rms, peak, clipped_fraction


def countdown() -> None:
    for remaining in range(
        COUNTDOWN_SECONDS,
        0,
        -1,
    ):
        print(
            f"Recording in {remaining}...",
            flush=True,
        )
        time.sleep(1)

    print("RECORDING NOW", flush=True)


def record_clip() -> np.ndarray:
    frame_count = round(
        SAMPLE_RATE * DURATION_SECONDS
    )

    audio = sd.rec(
        frame_count,
        samplerate=SAMPLE_RATE,
        channels=CHANNELS,
        dtype="float32",
        device=DEVICE_INDEX,
        blocking=False,
    )

    sd.wait()

    return np.asarray(audio, dtype=np.float32)


def write_manifest(
    manifest_path: Path,
    results: list[RecordingResult],
) -> None:
    fieldnames = list(
        RecordingResult.__dataclass_fields__.keys()
    )

    with manifest_path.open(
        "w",
        newline="",
        encoding="utf-8",
    ) as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=fieldnames,
        )
        writer.writeheader()

        for result in results:
            writer.writerow(asdict(result))


def main() -> int:
    root = Path(
        "/Users/aixtwilight/work_directory/EchoMem/"
        "EchoMem-wakeword-training/evaluation/recorded_pilot"
    )

    device = sd.query_devices(
        DEVICE_INDEX,
        kind="input",
    )

    sd.check_input_settings(
        device=DEVICE_INDEX,
        channels=CHANNELS,
        dtype="float32",
        samplerate=SAMPLE_RATE,
    )

    print("===== ECHOMEM RECORDED PILOT =====")
    print(f"Output directory: {root}")
    print(
        f"Microphone: {device['name']} "
        f"(device {DEVICE_INDEX})"
    )
    print(f"Sample rate: {SAMPLE_RATE} Hz")
    print(f"Clip duration: {DURATION_SECONDS} seconds")
    print()

    speaker_id = input(
        "Enter a non-sensitive speaker identifier "
        "(example: speaker_01): "
    ).strip()

    if not speaker_id:
        speaker_id = "speaker_01"

    session = datetime.now().strftime(
        "%Y%m%d-%H%M%S"
    )
    session_dir = root / speaker_id / session

    if session_dir.exists():
        raise RuntimeError(
            f"Session directory already exists: {session_dir}"
        )

    session_dir.mkdir(
        parents=True,
        exist_ok=False,
    )

    session_metadata = {
        "session": session,
        "speaker_id": speaker_id,
        "microphone": device["name"],
        "device_index": DEVICE_INDEX,
        "sample_rate": SAMPLE_RATE,
        "channels": CHANNELS,
        "duration_seconds_per_clip": DURATION_SECONDS,
        "created_at": datetime.now()
        .astimezone()
        .isoformat(),
        "recordings_remain_local": True,
        "purpose": (
            "EchoMem Hey Echo wake-word pilot evaluation"
        ),
    }

    (
        session_dir / "session.json"
    ).write_text(
        json.dumps(
            session_metadata,
            indent=2,
        ),
        encoding="utf-8",
    )

    planned = tasks()
    results: list[RecordingResult] = []

    print()
    print(
        f"This session contains {len(planned)} clips."
    )
    print(
        "Press Enter before each clip. "
        "Type q and press Enter to stop safely."
    )

    for position, task in enumerate(
        planned,
        start=1,
    ):
        category_dir = session_dir / task.category
        category_dir.mkdir(
            parents=True,
            exist_ok=True,
        )

        final_path = category_dir / f"{task.label}.wav"
        temporary_path = category_dir / (
            f".{task.label}.candidate.wav"
        )

        while True:
            print()
            print("=" * 60)
            print(
                f"Clip {position}/{len(planned)}"
            )
            print(f"Category: {task.category}")
            print(task.prompt)
            print("=" * 60)

            action = input(
                "Press Enter when ready, "
                "or type q to stop: "
            ).strip().lower()

            if action == "q":
                manifest = session_dir / "manifest.csv"
                write_manifest(
                    manifest,
                    results,
                )

                print()
                print("Recording stopped safely.")
                print(f"Partial manifest: {manifest}")
                return 2

            countdown()
            audio = record_clip()
            print("Recording complete.")

            rms, peak, clipped_fraction = metrics(
                audio
            )

            sf.write(
                temporary_path,
                audio,
                SAMPLE_RATE,
                subtype="PCM_16",
            )

            warnings: list[str] = []

            if not task.silence and rms < MIN_SPEECH_RMS:
                warnings.append(
                    "Audio is unusually quiet; speech "
                    "may not have been captured clearly."
                )

            if clipped_fraction > 0:
                warnings.append(
                    "Audio contains samples near clipping."
                )

            if task.silence and rms >= MIN_SPEECH_RMS:
                warnings.append(
                    "Silence clip contains noticeable sound."
                )

            print(f"RMS: {rms:.6f}")
            print(f"Peak: {peak:.6f}")
            print(
                "Near-clipped fraction: "
                f"{clipped_fraction:.8f}"
            )

            if warnings:
                print("Warnings:")
                for warning in warnings:
                    print(f"  - {warning}")
            else:
                print("Basic audio-quality checks passed.")

            decision = input(
                "Accept this clip? "
                "[Y]es / [r]ecord again / [q]uit: "
            ).strip().lower()

            if decision in ("", "y", "yes"):
                if final_path.exists():
                    final_path.unlink()

                shutil.move(
                    str(temporary_path),
                    str(final_path),
                )

                checksum = sha256_file(
                    final_path
                )

                result = RecordingResult(
                    file=str(
                        final_path.relative_to(
                            session_dir
                        )
                    ),
                    category=task.category,
                    label=task.label,
                    prompt=task.prompt,
                    expected_target=task.expected_target,
                    speaker_id=speaker_id,
                    microphone=device["name"],
                    device_index=DEVICE_INDEX,
                    sample_rate=SAMPLE_RATE,
                    channels=CHANNELS,
                    duration_seconds=DURATION_SECONDS,
                    rms=rms,
                    peak=peak,
                    clipped_fraction=clipped_fraction,
                    sha256=checksum,
                    recorded_at=datetime.now()
                    .astimezone()
                    .isoformat(),
                    accepted=True,
                    notes="; ".join(warnings),
                )

                results.append(result)
                print(f"Saved: {final_path}")
                break

            if decision in ("q", "quit"):
                temporary_path.unlink(
                    missing_ok=True
                )

                manifest = session_dir / "manifest.csv"
                write_manifest(
                    manifest,
                    results,
                )

                print()
                print("Recording stopped safely.")
                print(f"Partial manifest: {manifest}")
                return 2

            temporary_path.unlink(
                missing_ok=True
            )
            print("Repeating this clip.")

    manifest = session_dir / "manifest.csv"
    write_manifest(
        manifest,
        results,
    )

    summary = {
        "session_dir": str(session_dir),
        "manifest": str(manifest),
        "planned_clips": len(planned),
        "accepted_clips": len(results),
        "categories": {},
    }

    for result in results:
        summary["categories"].setdefault(
            result.category,
            0,
        )
        summary["categories"][
            result.category
        ] += 1

    (
        session_dir / "summary.json"
    ).write_text(
        json.dumps(
            summary,
            indent=2,
        ),
        encoding="utf-8",
    )

    print()
    print("===== PILOT RECORDING COMPLETED =====")
    print(
        json.dumps(
            summary,
            indent=2,
        )
    )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
