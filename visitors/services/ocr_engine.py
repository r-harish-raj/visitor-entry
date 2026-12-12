"""Tesseract discovery and OCR execution."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import copy
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np
import pytesseract
from PIL import Image, ImageDraw, ImageFont
from django.conf import settings
from pytesseract import Output, TesseractError, TesseractNotFoundError

Image.MAX_IMAGE_PIXELS = 60_000_000
logger = logging.getLogger(__name__)
_INFO_CACHE: dict | None = None
_INFO_CACHE_AT = 0.0
_INFO_CACHE_LOCK = threading.Lock()
_INFO_CACHE_SECONDS = 30


class OCRUnavailable(RuntimeError):
    pass


@dataclass
class OcrLine:
    words: list[tuple[str, float]]
    box: tuple[int, int, int, int]  # left, top, right, bottom

    @property
    def text(self) -> str:
        return " ".join(word for word, _ in self.words)


@dataclass
class OcrResult:
    text: str
    confidence: float
    psm: int
    variant: str
    lines: list[OcrLine] = field(default_factory=list)


def find_tesseract() -> str | None:
    configured = (settings.TESSERACT_CMD or os.environ.get("TESSERACT_CMD", "")).strip()
    candidates = [
        configured,
        shutil.which("tesseract") or "",
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        str(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Tesseract-OCR" / "tesseract.exe"),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return str(Path(candidate))
    return None


def _probe_engine() -> dict:
    command = find_tesseract()
    if not command:
        configured = (settings.TESSERACT_CMD or os.environ.get("TESSERACT_CMD", "")).strip()
        status = "CONFIGURATION_ERROR" if configured else "NOT_INSTALLED"
        return {
            "status": status,
            "available": False,
            "version": "",
            "languages": [],
            "opencv_version": cv2.__version__,
            "error": (
                f"Configured Tesseract executable was not found: {configured}"
                if configured
                else "Tesseract OCR is not installed or was not found. Install Tesseract 5 or set TESSERACT_CMD."
            ),
        }
    pytesseract.pytesseract.tesseract_cmd = command
    try:
        version_result = subprocess.run(
            [command, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        version_output = version_result.stdout or version_result.stderr
        if version_result.returncode != 0:
            raise OCRUnavailable("Tesseract did not complete its version check successfully.")
        version_match = re.search(r"tesseract\s+v?([\d.]+)", version_output, re.I)
        if not version_match:
            raise OCRUnavailable("Tesseract returned an unrecognised version response.")
        language_result = subprocess.run(
            [command, "--list-langs"],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if language_result.returncode != 0:
            raise OCRUnavailable("Tesseract could not list its installed language data.")
        languages_output = language_result.stdout
        languages = [
            line.strip()
            for line in languages_output.splitlines()[1:]
            if line.strip() and not line.strip().startswith("List")
        ]
        required_languages = [
            language.strip()
            for language in settings.OCR_LANGUAGES.split("+")
            if language.strip()
        ]
        missing_languages = [language for language in required_languages if language not in languages]
        if missing_languages:
            return {
                "status": "CONFIGURATION_ERROR",
                "available": False,
                "version": version_match.group(1),
                "languages": languages,
                "opencv_version": cv2.__version__,
                "error": "Tesseract language data is missing: " + ", ".join(missing_languages),
            }

        cv2.cvtColor(np.zeros((2, 2, 3), dtype=np.uint8), cv2.COLOR_RGB2GRAY)
        image = Image.new("RGB", (1000, 180), "white")
        draw = ImageDraw.Draw(image)
        font_path = Path(r"C:\Windows\Fonts\arial.ttf")
        font = (
            ImageFont.truetype(str(font_path), 64)
            if font_path.is_file()
            else ImageFont.load_default(size=64)
        )
        draw.text((35, 45), "MILL GATE OCR CHECK", fill="black", font=font)
        sample = pytesseract.image_to_string(
            image,
            lang=settings.OCR_LANGUAGES,
            config="--oem 3 --psm 7",
            timeout=10,
        )
        if "MILL" not in sample.upper() or "GATE" not in sample.upper():
            raise OCRUnavailable("Tesseract started but did not pass its text recognition check.")
        return {
            "status": "READY",
            "available": True,
            "version": version_match.group(1) if version_match else "",
            "languages": languages,
            "command": command,
            "opencv_version": cv2.__version__,
            "error": "",
        }
    except Exception as exc:
        return {
            "status": "SERVICE_ERROR",
            "available": False,
            "version": "",
            "languages": [],
            "opencv_version": cv2.__version__,
            "error": f"Tesseract could not be started: {exc}",
        }


def engine_info(force: bool = False) -> dict:
    """Return OCR and OpenCV health independently of scanner hardware."""
    global _INFO_CACHE, _INFO_CACHE_AT
    with _INFO_CACHE_LOCK:
        if (
            not force
            and _INFO_CACHE is not None
            and time.monotonic() - _INFO_CACHE_AT < _INFO_CACHE_SECONDS
        ):
            return copy.deepcopy(_INFO_CACHE)
        info = _probe_engine()
        _INFO_CACHE = info
        _INFO_CACHE_AT = time.monotonic()
    logger.info(
        "OCR health check status=%s version=%s opencv=%s",
        info["status"],
        info.get("version") or "unavailable",
        info.get("opencv_version") or "unavailable",
    )
    return copy.deepcopy(info)


def _configure_engine() -> None:
    info = engine_info()
    if not info["available"]:
        raise OCRUnavailable(info["error"])
    pytesseract.pytesseract.tesseract_cmd = info["command"]


def detect_orientation(image: Image.Image) -> int:
    """Return a Tesseract OSD rotation (0/90/180/270) with a confidence guard."""
    info = engine_info()
    if not info["available"]:
        return 0
    try:
        osd = pytesseract.image_to_osd(
            image,
            config="--psm 0 -c min_characters_to_try=8",
            timeout=20,
        )
    except (TesseractError, TesseractNotFoundError, RuntimeError, OSError, ValueError):
        return 0
    rotate_match = re.search(r"Rotate:\s*(\d+)", osd)
    confidence_match = re.search(r"Orientation confidence:\s*([\d.]+)", osd)
    if not rotate_match:
        return 0
    confidence = float(confidence_match.group(1)) if confidence_match else 0.0
    rotation = int(rotate_match.group(1)) % 360
    if confidence < 3.0 or rotation not in {0, 90, 180, 270}:
        return 0
    return rotation


def _image_to_data(image: np.ndarray, psm: int, whitelist: str = "") -> OcrResult:
    pil_image = Image.fromarray(image)
    config = f"--oem 3 --psm {psm} -c preserve_interword_spaces=1"
    if whitelist:
        config += f" -c tessedit_char_whitelist={whitelist}"
    data = pytesseract.image_to_data(
        pil_image,
        lang=settings.OCR_LANGUAGES,
        config=config,
        output_type=Output.DICT,
        timeout=settings.OCR_TIMEOUT_SECONDS,
    )

    line_words: dict[tuple[int, int, int], list[tuple[int, str, float]]] = {}
    line_boxes: dict[tuple[int, int, int], list[tuple[int, int, int, int]]] = {}
    confidences: list[tuple[float, int]] = []
    for index, raw_text in enumerate(data.get("text", [])):
        word = (raw_text or "").strip()
        if not word:
            continue
        try:
            confidence = float(data["conf"][index])
        except (KeyError, TypeError, ValueError):
            confidence = -1.0
        key = (
            int(data["block_num"][index]),
            int(data["par_num"][index]),
            int(data["line_num"][index]),
        )
        line_words.setdefault(key, []).append((int(data["word_num"][index]), word, confidence))
        left, top = int(data["left"][index]), int(data["top"][index])
        line_boxes.setdefault(key, []).append(
            (left, top, left + int(data["width"][index]), top + int(data["height"][index]))
        )
        if confidence >= 0:
            confidences.append((confidence, max(1, len(word))))

    lines: list[OcrLine] = []
    for key in sorted(line_words):
        words = sorted(line_words[key], key=lambda item: item[0])
        boxes = np.asarray(line_boxes[key])
        lines.append(OcrLine(
            words=[(item[1], item[2]) for item in words],
            box=(
                int(boxes[:, 0].min()), int(boxes[:, 1].min()),
                int(boxes[:, 2].max()), int(boxes[:, 3].max()),
            ),
        ))

    total_weight = sum(weight for _, weight in confidences)
    mean_confidence = (
        sum(conf * weight for conf, weight in confidences) / total_weight
        if total_weight
        else 0.0
    )
    return OcrResult(
        text="\n".join(line.text for line in lines),
        confidence=round(mean_confidence, 2),
        psm=psm,
        variant="",
        lines=lines,
    )


def score(result: OcrResult) -> float:
    upper = result.text.upper()
    keywords = (
        "NAME", "DOB", "DATE OF BIRTH", "ADDRESS", "AADHAAR", "AADHAR",
        "INCOME TAX", "ELECTION", "ELECTOR", "PASSPORT", "LICENCE", "LICENSE",
        "GENDER", "FATHER", "SIGNATURE", "GOVERNMENT OF INDIA",
    )
    bonus = sum(1 for keyword in keywords if keyword in upper)
    return result.confidence * 0.7 + min(len(result.text) / 40.0, 18.0) + bonus * 4.0


# Uniform-block mode suits a straightened card; sparse mode recovers text that
# sits in separate columns and gives an independent second opinion.
READ_PLAN = (("enhanced", 6), ("gray", 11))


def read_document(variants: dict[str, np.ndarray]) -> list[OcrResult]:
    """Read every planned variant; the best-scoring read comes first."""
    _configure_engine()
    results: list[OcrResult] = []
    for name, psm in READ_PLAN:
        if name not in variants:
            continue
        try:
            result = _image_to_data(variants[name], psm=psm)
        except (TesseractError, TesseractNotFoundError, RuntimeError, OSError, ValueError):
            logger.warning("Tesseract pass failed: variant=%s psm=%s", name, psm)
            continue
        result.variant = name
        results.append(result)
    if not results:
        raise OCRUnavailable("Tesseract could not read the captured image.")
    return sorted(results, key=score, reverse=True)


def read_line(image: np.ndarray, box: tuple[int, int, int, int], whitelist: str = "") -> OcrResult:
    """Re-read one text line on its own, enlarged, in single-line mode."""
    height, width = image.shape[:2]
    left, top, right, bottom = box
    margin = max(6, int((bottom - top) * 0.45))
    crop = image[
        max(0, top - margin): min(height, bottom + margin),
        max(0, left - margin): min(width, right + margin),
    ]
    if crop.size == 0:
        return OcrResult("", 0.0, 7, "line")
    # Tesseract's LSTM model is most accurate near 50 px line height.
    scale = min(3.0, max(0.5, 52 / max(1, bottom - top)))
    crop = cv2.resize(
        crop, None, fx=scale, fy=scale,
        interpolation=cv2.INTER_CUBIC if scale > 1 else cv2.INTER_AREA,
    )
    crop = cv2.copyMakeBorder(crop, 12, 12, 12, 12, cv2.BORDER_REPLICATE)
    try:
        result = _image_to_data(crop, psm=7, whitelist=whitelist)
    except (TesseractError, TesseractNotFoundError, RuntimeError, OSError, ValueError):
        return OcrResult("", 0.0, 7, "line")
    result.variant = "line"
    return result
