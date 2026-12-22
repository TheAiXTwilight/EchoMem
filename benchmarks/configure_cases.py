#!/usr/bin/env python3
"""Interactively configure private EchoMem Recall@5 benchmark cases."""

from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PATH = ROOT / "benchmarks" / "cases.json"


def prompt_nonempty(label: str) -> str:
    while True:
        try:
            value = input(label).strip()
        except EOFError:
            print()
            raise SystemExit(
                "Interactive input is unavailable. "
                "Run this script directly in a terminal."
            )

        if value:
            return value

        print("Value cannot be empty.")


def main() -> None:
    if not PATH.is_file():
        raise SystemExit(
            f"Benchmark case file missing: {PATH}"
        )

    payload = json.loads(
        PATH.read_text(
            encoding="utf-8",
            errors="strict",
        )
    )
    cases = payload.get("cases", [])

    if len(cases) < 5:
        raise SystemExit(
            "At least five case templates are required."
        )

    backup = PATH.with_name(
        "cases.before-"
        + datetime.now().strftime(
            "%Y%m%d-%H%M%S"
        )
        + ".json"
    )
    shutil.copy2(PATH, backup)

    print("EchoMem private benchmark configurator")
    print()
    print(
        "Enter five questions whose expected memories "
        "you already know."
    )
    print(
        "Expected phrases are used only to calculate "
        "retrieval Recall@5."
    )
    print(
        "Separate alternative expected phrases with |."
    )
    print(
        "Do not enter passwords, tokens, keys, account "
        "numbers, or highly sensitive text."
    )
    print()

    configured = []

    for index, template in enumerate(
        cases,
        start=1,
    ):
        case_id = str(
            template.get(
                "id",
                f"case-{index}",
            )
        ).strip()

        print("=" * 60)
        print(f"Case {index}: {case_id}")
        print(
            "Example:",
            template.get("question", ""),
        )

        question = prompt_nonempty(
            "Benchmark question: "
        )

        while True:
            raw = prompt_nonempty(
                "Expected phrase(s), separated by |: "
            )

            expected = [
                item.strip()
                for item in raw.split("|")
                if item.strip()
            ]

            if expected:
                break

        configured.append({
            "id": case_id,
            "enabled": True,
            "question": question,
            "expected_any": expected,
        })

        print(
            f"Saved {case_id} with "
            f"{len(expected)} expected phrase(s)."
        )
        print()

    payload["cases"] = configured

    PATH.write_text(
        json.dumps(
            payload,
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    print("=" * 60)
    print("Benchmark workload configured.")
    print(f"Enabled cases: {len(configured)}")
    print(f"Backup: {backup}")
    print()
    print(
        "Do not share cases.json if it contains "
        "private information."
    )


if __name__ == "__main__":
    main()
