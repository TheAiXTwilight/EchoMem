from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from livekit.wakeword import WakeWordModel


THRESHOLDS = (
    0.50,
    0.55,
    0.60,
    0.65,
    0.70,
    0.75,
    0.80,
)

EXPECTED_CATEGORY_COUNTS = {
    "positive": 5,
    "near_miss": 6,
    "partial": 6,
    "ordinary_speech": 3,
    "silence": 1,
}


def parse_bool(value: str) -> bool:
    return value.strip().lower() in {
        "1",
        "true",
        "yes",
        "y",
    }


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()

    with path.open("rb") as handle:
        for chunk in iter(
            lambda: handle.read(1024 * 1024),
            b"",
        ):
            digest.update(chunk)

    return digest.hexdigest()


def audio_metrics(
    audio: np.ndarray,
) -> tuple[float, float, float]:
    x = np.asarray(
        audio,
        dtype=np.float32,
    ).reshape(-1)

    if not len(x):
        return 0.0, 0.0, 0.0

    rms = float(
        np.sqrt(
            np.mean(
                np.square(x, dtype=np.float64)
            )
        )
    )
    peak = float(np.max(np.abs(x)))
    clipped_fraction = float(
        np.mean(np.abs(x) >= 0.98)
    )

    return rms, peak, clipped_fraction


def safe_divide(
    numerator: int,
    denominator: int,
) -> float | None:
    if denominator == 0:
        return None

    return numerator / denominator


def round_optional(
    value: float | None,
    digits: int = 6,
) -> float | None:
    if value is None:
        return None

    return round(value, digits)


def confusion_metrics(
    rows: list[dict[str, Any]],
    threshold: float,
) -> dict[str, Any]:
    tp = fp = tn = fn = 0

    for row in rows:
        actual = bool(row["expected_target"])
        predicted = float(row["maximum_score"]) >= threshold

        if actual and predicted:
            tp += 1
        elif actual and not predicted:
            fn += 1
        elif not actual and predicted:
            fp += 1
        else:
            tn += 1

    recall = safe_divide(tp, tp + fn)
    specificity = safe_divide(tn, tn + fp)
    precision = safe_divide(tp, tp + fp)
    false_positive_rate = safe_divide(
        fp,
        fp + tn,
    )
    accuracy = safe_divide(
        tp + tn,
        tp + tn + fp + fn,
    )

    if (
        precision is None
        or recall is None
        or precision + recall == 0
    ):
        f1 = None
    else:
        f1 = (
            2
            * precision
            * recall
            / (precision + recall)
        )

    return {
        "threshold": threshold,
        "true_positives": tp,
        "false_negatives": fn,
        "false_positives": fp,
        "true_negatives": tn,
        "recall": round_optional(recall),
        "specificity": round_optional(
            specificity
        ),
        "precision": round_optional(
            precision
        ),
        "f1": round_optional(f1),
        "false_positive_rate": round_optional(
            false_positive_rate
        ),
        "accuracy": round_optional(accuracy),
    }


def category_summary(
    rows: list[dict[str, Any]],
    threshold: float,
) -> dict[str, dict[str, Any]]:
    grouped: dict[
        str,
        list[dict[str, Any]],
    ] = defaultdict(list)

    for row in rows:
        grouped[str(row["category"])].append(row)

    summary: dict[str, dict[str, Any]] = {}

    for category, category_rows in sorted(
        grouped.items()
    ):
        scores = [
            float(row["maximum_score"])
            for row in category_rows
        ]

        detected = sum(
            score >= threshold
            for score in scores
        )

        summary[category] = {
            "clips": len(category_rows),
            "detections": detected,
            "minimum_score": round(
                min(scores),
                6,
            ),
            "maximum_score": round(
                max(scores),
                6,
            ),
            "mean_score": round(
                float(np.mean(scores)),
                6,
            ),
        }

    return summary


def write_csv(
    path: Path,
    rows: list[dict[str, Any]],
) -> None:
    if not rows:
        raise ValueError(
            f"Cannot write empty CSV: {path}"
        )

    with path.open(
        "w",
        newline="",
        encoding="utf-8",
    ) as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=list(rows[0]),
        )
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--model",
        required=True,
    )
    parser.add_argument(
        "--session",
        required=True,
    )
    parser.add_argument(
        "--output",
        required=True,
    )
    args = parser.parse_args()

    model_path = Path(args.model).resolve()
    session_dir = Path(args.session).resolve()
    output_dir = Path(args.output).resolve()
    manifest_path = session_dir / "manifest.csv"

    if not model_path.is_file():
        raise FileNotFoundError(
            f"Model not found: {model_path}"
        )

    if not manifest_path.is_file():
        raise FileNotFoundError(
            f"Manifest not found: {manifest_path}"
        )

    output_dir.mkdir(
        parents=True,
        exist_ok=True,
    )

    with manifest_path.open(
        newline="",
        encoding="utf-8",
    ) as handle:
        manifest_rows = list(
            csv.DictReader(handle)
        )

    if len(manifest_rows) != 21:
        raise RuntimeError(
            "Expected 21 manifest entries, "
            f"found {len(manifest_rows)}."
        )

    category_counts: dict[str, int] = (
        defaultdict(int)
    )

    for row in manifest_rows:
        category_counts[row["category"]] += 1

    if dict(category_counts) != EXPECTED_CATEGORY_COUNTS:
        raise RuntimeError(
            "Unexpected category counts: "
            f"{dict(category_counts)}"
        )

    detector = WakeWordModel(
        models=[model_path],
        sample_rate=48000,
    )

    if detector.model_names != [
        model_path.stem
    ]:
        raise RuntimeError(
            "Unexpected model names: "
            f"{detector.model_names}"
        )

    model_name = detector.model_names[0]
    scored_rows: list[dict[str, Any]] = []

    print("===== OFFLINE PILOT SCORING =====")
    print("Model:", model_path)
    print("Session:", session_dir)
    print("Clips:", len(manifest_rows))
    print()

    for index, manifest in enumerate(
        manifest_rows,
        start=1,
    ):
        relative_path = Path(manifest["file"])
        audio_path = session_dir / relative_path

        if not audio_path.is_file():
            raise FileNotFoundError(
                f"Missing WAV: {audio_path}"
            )

        actual_checksum = sha256_file(
            audio_path
        )
        expected_checksum = manifest[
            "sha256"
        ].strip().lower()

        if actual_checksum != expected_checksum:
            raise RuntimeError(
                "Checksum mismatch for "
                f"{relative_path}: "
                f"expected {expected_checksum}, "
                f"found {actual_checksum}"
            )

        audio, sample_rate = sf.read(
            audio_path,
            dtype="float32",
            always_2d=True,
        )

        if audio.shape[1] != 1:
            raise RuntimeError(
                f"Expected mono audio: {relative_path}"
            )

        mono = np.ascontiguousarray(
            audio[:, 0],
            dtype=np.float32,
        )

        if sample_rate != 48000:
            raise RuntimeError(
                f"Expected 48000 Hz for "
                f"{relative_path}, found "
                f"{sample_rate}"
            )

        duration = len(mono) / sample_rate
        rms, peak, clipped_fraction = (
            audio_metrics(mono)
        )

        if not math.isclose(
            duration,
            3.0,
            abs_tol=0.02,
        ):
            raise RuntimeError(
                f"Unexpected duration for "
                f"{relative_path}: {duration}"
            )

        detector.reset()
        scores = detector.predict(mono)
        maximum_score = float(
            scores[model_name]
        )

        expected_target = parse_bool(
            manifest["expected_target"]
        )

        scored = {
            "index": index,
            "file": relative_path.as_posix(),
            "category": manifest["category"],
            "label": manifest["label"],
            "expected_target": expected_target,
            "sample_rate": sample_rate,
            "channels": 1,
            "duration_seconds": round(
                duration,
                6,
            ),
            "rms": round(rms, 8),
            "peak": round(peak, 8),
            "clipped_fraction": round(
                clipped_fraction,
                10,
            ),
            "maximum_score": round(
                maximum_score,
                8,
            ),
            "detected_at_0_50": (
                maximum_score >= 0.50
            ),
            "correct_at_0_50": (
                maximum_score >= 0.50
            )
            == expected_target,
            "sha256": actual_checksum,
        }

        scored_rows.append(scored)

        print(
            f"{index:02d}/21 "
            f"{relative_path.as_posix():55} "
            f"score={maximum_score:.6f} "
            f"expected={'target' if expected_target else 'negative'} "
            f"detected={maximum_score >= 0.50}"
        )

    threshold_rows = [
        confusion_metrics(
            scored_rows,
            threshold,
        )
        for threshold in THRESHOLDS
    ]

    default_threshold = 0.50
    default_metrics = confusion_metrics(
        scored_rows,
        default_threshold,
    )
    categories = category_summary(
        scored_rows,
        default_threshold,
    )

    positive_scores = [
        float(row["maximum_score"])
        for row in scored_rows
        if row["expected_target"]
    ]

    negative_scores = [
        float(row["maximum_score"])
        for row in scored_rows
        if not row["expected_target"]
    ]

    summary = {
        "evaluated_at": datetime.now()
        .astimezone()
        .isoformat(),
        "model": str(model_path),
        "model_sha256": sha256_file(
            model_path
        ),
        "session": str(session_dir),
        "speaker_count": 1,
        "total_clips": len(scored_rows),
        "positive_clips": len(
            positive_scores
        ),
        "negative_clips": len(
            negative_scores
        ),
        "default_threshold": (
            default_threshold
        ),
        "default_metrics": (
            default_metrics
        ),
        "category_summary_at_0_50": (
            categories
        ),
        "positive_score_range": {
            "minimum": round(
                min(positive_scores),
                6,
            ),
            "maximum": round(
                max(positive_scores),
                6,
            ),
            "mean": round(
                float(
                    np.mean(
                        positive_scores
                    )
                ),
                6,
            ),
        },
        "negative_score_range": {
            "minimum": round(
                min(negative_scores),
                6,
            ),
            "maximum": round(
                max(negative_scores),
                6,
            ),
            "mean": round(
                float(
                    np.mean(
                        negative_scores
                    )
                ),
                6,
            ),
        },
        "thresholds": threshold_rows,
        "limitations": [
            "Single recorded speaker.",
            "Only five positive clips.",
            "Only sixteen negative clips.",
            "Recordings were created after model training but do not constitute a multi-speaker benchmark.",
            "No long-duration false-alarms-per-hour measurement.",
            "No noisy-room, distance, or cross-device evaluation.",
        ],
    }

    scores_path = (
        output_dir / "pilot_scores.csv"
    )
    thresholds_path = (
        output_dir
        / "threshold_summary.csv"
    )
    summary_path = (
        output_dir
        / "evaluation_summary.json"
    )
    report_path = (
        output_dir
        / "evaluation_report.md"
    )

    write_csv(
        scores_path,
        scored_rows,
    )
    write_csv(
        thresholds_path,
        threshold_rows,
    )

    summary_path.write_text(
        json.dumps(
            summary,
            indent=2,
        ),
        encoding="utf-8",
    )

    report_lines = [
        "# EchoMem Hey Echo Recorded Pilot",
        "",
        f"- Model SHA-256: `{summary['model_sha256']}`",
        f"- Speaker count: {summary['speaker_count']}",
        f"- Positive clips: {summary['positive_clips']}",
        f"- Negative clips: {summary['negative_clips']}",
        f"- Default threshold: {default_threshold:.2f}",
        "",
        "## Results at threshold 0.50",
        "",
        "| Metric | Value |",
        "|---|---:|",
    ]

    for key in (
        "true_positives",
        "false_negatives",
        "false_positives",
        "true_negatives",
        "recall",
        "specificity",
        "precision",
        "f1",
        "accuracy",
    ):
        report_lines.append(
            f"| {key.replace('_', ' ').title()} "
            f"| {default_metrics[key]} |"
        )

    report_lines.extend(
        [
            "",
            "## Category results",
            "",
            "| Category | Clips | Detections | Minimum score | Maximum score | Mean score |",
            "|---|---:|---:|---:|---:|---:|",
        ]
    )

    for category, values in categories.items():
        report_lines.append(
            f"| {category} "
            f"| {values['clips']} "
            f"| {values['detections']} "
            f"| {values['minimum_score']} "
            f"| {values['maximum_score']} "
            f"| {values['mean_score']} |"
        )

    report_lines.extend(
        [
            "",
            "## Limitations",
            "",
        ]
    )

    for limitation in summary[
        "limitations"
    ]:
        report_lines.append(
            f"- {limitation}"
        )

    report_path.write_text(
        "\n".join(report_lines) + "\n",
        encoding="utf-8",
    )

    print()
    print("===== DEFAULT THRESHOLD RESULT =====")
    print(
        json.dumps(
            default_metrics,
            indent=2,
        )
    )

    print()
    print("===== CATEGORY SUMMARY =====")
    print(
        json.dumps(
            categories,
            indent=2,
        )
    )

    print()
    print("===== THRESHOLD SWEEP =====")

    for item in threshold_rows:
        print(
            f"threshold={item['threshold']:.2f} "
            f"TP={item['true_positives']} "
            f"FN={item['false_negatives']} "
            f"FP={item['false_positives']} "
            f"TN={item['true_negatives']} "
            f"recall={item['recall']} "
            f"specificity={item['specificity']}"
        )

    print()
    print("===== OUTPUTS =====")
    print("Scores:", scores_path)
    print("Thresholds:", thresholds_path)
    print("Summary:", summary_path)
    print("Report:", report_path)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
