from __future__ import annotations

import argparse
import json
import queue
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
    parser.add_argument("--duration", type=float, required=True)
    parser.add_argument("--label", required=True)
    args = parser.parse_args()

    if args.duration <= 0 or args.duration > 3600:
        raise ValueError(
            "Duration must be greater than zero "
            "and no more than 3600 seconds."
        )

    model_path = Path(args.model).resolve()

    if not model_path.is_file():
        raise FileNotFoundError(model_path)

    sd.check_input_settings(
        device=args.device,
        channels=1,
        dtype="float32",
        samplerate=args.sample_rate,
    )

    device_info = sd.query_devices(
        args.device,
        kind="input",
    )

    frame_samples = round(args.sample_rate * 0.080)
    frames: queue.Queue[np.ndarray] = queue.Queue(maxsize=100)

    dropped_frames = 0
    detector = WakeWordModel(
        models=[model_path],
        sample_rate=args.sample_rate,
    )

    model_name = detector.model_names[0]
    last_detection = -float("inf")
    detections = 0
    maximum_score = 0.0
    processed_frames = 0
    started = time.monotonic()

    def callback(
        indata: np.ndarray,
        frame_count: int,
        time_info: object,
        status: sd.CallbackFlags,
    ) -> None:
        nonlocal dropped_frames

        if status:
            print(
                json.dumps(
                    {
                        "event": "audio_status",
                        "label": args.label,
                        "status": str(status),
                    }
                ),
                flush=True,
            )

        frame = np.asarray(
            indata[:, 0],
            dtype=np.float32,
        ).copy()

        try:
            frames.put_nowait(frame)
        except queue.Full:
            dropped_frames += 1

    print(
        json.dumps(
            {
                "event": "start",
                "label": args.label,
                "time": datetime.now()
                .astimezone()
                .isoformat(),
                "model": str(model_path),
                "device_index": args.device,
                "device_name": device_info["name"],
                "sample_rate": args.sample_rate,
                "threshold": args.threshold,
                "duration_seconds": args.duration,
            }
        ),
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
        while time.monotonic() - started < args.duration:
            try:
                frame = frames.get(timeout=0.25)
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

                print(
                    json.dumps(
                        {
                            "event": "detection",
                            "label": args.label,
                            "number": detections,
                            "elapsed_seconds": round(
                                now - started,
                                3,
                            ),
                            "score": round(score, 6),
                        }
                    ),
                    flush=True,
                )

                detector.reset()

    summary = {
        "event": "summary",
        "label": args.label,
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
