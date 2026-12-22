"""Low-memory, fully local OCR using RapidOCR/ONNX Runtime when installed."""
from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass
class OCRResult:
    text: str
    confidence: float
    blocks: list[dict[str, Any]]
    engine: str
    available: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class RapidOCREngine:
    name = "rapidocr-onnxruntime"

    def __init__(self) -> None:
        self._engine: Any = None

    def _load(self) -> Any:
        if self._engine is not None:
            return self._engine
        try:
            # Current RapidOCR package.
            from rapidocr import RapidOCR
        except ImportError:
            try:
                # Compatibility with earlier package name.
                from rapidocr_onnxruntime import RapidOCR
            except ImportError as exc:
                raise RuntimeError("install 'rapidocr' and 'onnxruntime' for local OCR") from exc
        self._engine = RapidOCR()
        return self._engine

    async def available(self) -> tuple[bool, str]:
        """Check package presence without constructing ONNX sessions."""
        from importlib.util import find_spec
        if find_spec("rapidocr") or find_spec("rapidocr_onnxruntime"):
            return True, f"{self.name} installed; loads lazily"
        return False, "install 'rapidocr' and 'onnxruntime' for local OCR"

    async def extract(self, image: str | Path) -> OCRResult:
        return await asyncio.to_thread(self._extract, str(image))

    def _extract(self, image: str) -> OCRResult:
        engine = self._load()
        output = engine(image)
        # rapidocr >= 3 returns an object; older versions return (rows, elapsed).
        rows = getattr(output, "txts", None)
        scores = getattr(output, "scores", None)
        boxes = getattr(output, "boxes", None)
        blocks: list[dict[str, Any]] = []
        if rows is not None:
            for i, text in enumerate(rows):
                score = float(scores[i]) if scores is not None else 0.0
                box = boxes[i].tolist() if boxes is not None and hasattr(boxes[i], "tolist") else (boxes[i] if boxes is not None else None)
                blocks.append({"text": str(text), "confidence": score, "box": box})
        else:
            legacy = output[0] if isinstance(output, tuple) else output
            for row in legacy or []:
                if len(row) >= 3:
                    box, text, score = row[0], row[1], row[2]
                    blocks.append({"text": str(text), "confidence": float(score), "box": box})
        text = "\n".join(b["text"] for b in blocks if b["text"].strip())
        confidence = sum(b["confidence"] for b in blocks) / len(blocks) if blocks else 0.0
        return OCRResult(text=text, confidence=confidence, blocks=blocks, engine=self.name)

    def describe(self) -> dict[str, Any]:
        return {
            "engine": self.name,
            "loaded": self._engine is not None,
        }

    def unload(self) -> None:
        self._engine = None


ocr = RapidOCREngine()
