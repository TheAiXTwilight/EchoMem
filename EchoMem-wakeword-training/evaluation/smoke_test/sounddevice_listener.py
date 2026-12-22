from __future__ import annotations

import argparse
import json
import queue
import signal
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import sounddevice as sd

from livekit.wakeword import WakeWordModel


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--device", type=int, default=1)
    parser.add_argument("--sample-rate", type=int, default=48000)
    parser.add_argument("--threshold", type=float, default=0.5)
    parser.add_argument("--debounce", type=float, default=1.5)
    args = parser.parse_args()

    model_path = Path(args.model).resolve()

    if not model_path.is_file():
        raise FileNotFoundError(model_path)

    if not 0.0 < args.threshold < 1.0:
        raise ValueError("Threshold must be between 0 and 1.")

    device_info = sd.query_devices(
        args.device,
        kind="input",
    )

    sd.check_input_settings(
        device=args.device,
        channels=1,
        dtype="float32",
        samplerate=args.sample_rate,
    )

    frame_samples = round(args.sample_rate * 0.080)
    audio_queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=100)
    stop = False
    dropped_frames = 0

    detector = WakeWordModel(
        models=[model_path],
        sample_rate=args.sample_rate,
    )

    if detector.model_names != [model_path.stem]:
        raise RuntimeError(
            f"Unexpected loaded model names: {detector.model_names}"
        )

    model_name = detector.model_names[0]
    last_detection = -float("inf")
    maximum_score = 0.0
    processed_frames = 0
    detections = 0
    started = time.monotonic()

    def request_stop(*_: object) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    def callback(
        indata: np.ndarray,
        frames: int,
        time_info: object,
        status: sd.CallbackFlags,
    ) -> None:
        nonlocal dropped_frames

        if status:
            print(
                f"AUDIO_STATUS {status}",
                file=sys.stderr,
                flush=True,
            )

        if frames != frame_samples:
            print(
                f"FRAME_SIZE_WARNING expected={frame_samples} "
                f"actual={frames}",
                file=sys.stderr,
                flush=True,
            )

        frame = np.asarray(
            indata[:, 0],
            dtype=np.float32,
        ).copy()

        try:
            audio_queue.put_nowait(frame)
        except queue.Full:
            dropped_frames += 1

    header = {
        "event": "start",
        "time": datetime.now().astimezone().isoformat(),
        "model": str(model_path),
        "model_name": model_name,
        "device_index": args.device,
        "device_name": device_info["name"],
        "sample_rate": args.sample_rate,
        "frame_samples": frame_samples,
        "threshold": args.threshold,
        "debounce_seconds": args.debounce,
    }

    print(json.dumps(header), flush=True)
    print(
        "LISTENING: press Control-C after completing the test sequence.",
        flush=True,
    )

    with sd.InputStream(
        device=args.device,
        samplerate=args.sample_rate,
        channels=1,
        dtype="float32",
        blocksize=frame_samples,
        callback=callback,
    ):
        while not stop:
            try:
                frame = audio_queue.get(timeout=0.25)
            except queue.Empty:
                continue

            scores = detector.predict(frame)
            score = float(scores[model_name])

            processed_frames += 1
            maximum_score = max(maximum_score, score)

            now = time.monotonic()

            if (
                score >= args.threshold
                and now - last_detection >= args.debounce
            ):
                detections += 1
                last_detection = now

                event = {
                    "event": "detection",
                    "number": detections,
                    "elapsed_seconds": round(
                        now - started,
                        3,
                    ),
                    "score": round(score, 6),
                    "time": datetime.now()
                    .astimezone()
                    .isoformat(),
                }

                print(json.dumps(event), flush=True)
                detector.reset()

    summary = {
        "event": "summary",
        "elapsed_seconds": round(
            time.monotonic() - started,
            3,
        ),
        "detections": detections,
        "maximum_score": round(maximum_score, 6),
        "processed_frames": processed_frames,
        "dropped_frames": dropped_frames,
    }

    print(json.dumps(summary), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
