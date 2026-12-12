"""End-to-end OCR orchestration: orientation, enhancement, OCR, field mapping."""
from __future__ import annotations

import logging
import re
from pathlib import Path

from PIL import Image, ImageOps

from . import extraction, ocr_engine, preprocess

logger = logging.getLogger(__name__)


def _progress(callback, stage: str, percent: int, message: str) -> None:
    if callback:
        try:
            callback(stage, percent, message)
        except Exception:  # progress reporting must never break a scan
            logger.debug("OCR progress callback failed", exc_info=True)


def _dedupe(values: list[str]) -> list[str]:
    seen = set()
    output = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            output.append(value)
    return output


def _core_requirements(document_type: str, fields: dict) -> list[str]:
    name = bool(fields.get("visitor_name"))
    id_number = bool(fields.get("id_number"))
    dob = bool(fields.get("date_of_birth"))
    address = bool(fields.get("address"))
    gender = bool(fields.get("gender"))

    if document_type == extraction.DOC_AADHAAR:
        checks = [("visitor name", name), ("Aadhaar number", id_number), ("date of birth or gender", dob or gender)]
    elif document_type == extraction.DOC_PAN:
        checks = [("visitor name", name), ("PAN number", id_number), ("date of birth", dob)]
    elif document_type == extraction.DOC_VOTER:
        checks = [("visitor name", name), ("EPIC number", id_number), ("address", address)]
    elif document_type in {extraction.DOC_DL, extraction.DOC_PASSPORT}:
        checks = [("visitor name", name), ("ID number", id_number), ("date of birth", dob)]
    else:
        checks = [("visitor name", name), ("ID number", id_number)]
    return [label for label, present in checks if not present]


def _orientation_from_file(image_path: str) -> int:
    try:
        with Image.open(image_path) as image:
            image = ImageOps.exif_transpose(image).convert("RGB")
            return ocr_engine.detect_orientation(image)
    except Exception:
        logger.debug("Orientation detection failed", exc_info=True)
        return 0


def _orientation_quality(result) -> float:
    """Rank OCR results for orientation retries without trusting OSD alone."""
    return result.confidence + min(len(result.text) / 80.0, 12.0)


def process_document(image_path: str, progress=None) -> dict:
    """Run the real OCR pipeline and return mapped fields plus quality status."""
    info = ocr_engine.engine_info()
    if not info["available"]:
        raise ocr_engine.OCRUnavailable(info["error"])

    _progress(progress, "PREPROCESSING", 12, "Loading and enhancing the scanned document")
    rotation = _orientation_from_file(image_path)
    variants = preprocess.prepare_variants(image_path, rotation=rotation)

    _progress(progress, "OCR", 55, "Reading text from the identity document")
    best = ocr_engine.run_ocr(variants)

    # Tesseract OSD can misjudge a clean card. If the rotated read is weak,
    # compare it with the original orientation and keep the better result.
    if rotation and best.confidence < 55:
        original_variants = preprocess.prepare_variants(image_path, rotation=0)
        original_best = ocr_engine.run_ocr(original_variants)
        if _orientation_quality(original_best) > _orientation_quality(best):
            best = original_best
            rotation = 0

    text = (best.text or "").strip()

    _progress(progress, "EXTRACTING", 86, "Mapping extracted text to visitor fields")
    extracted = extraction.extract_identity_fields(text)
    fields = extracted["fields"]
    document_type = extracted["document_type"]
    warnings = list(extracted["warnings"])

    if best.confidence and best.confidence < 45:
        warnings.append(
            f"Low OCR confidence ({best.confidence:.0f}%). Verify every extracted field."
        )

    missing = _core_requirements(document_type, fields)
    if len(text) < 10 or (not fields.get("visitor_name") and not fields.get("id_number")):
        ocr_status = "FAILED"
        warnings.append(
            "The identity fields could not be read reliably. Capture again with the "
            "document flat, straight and well lit, filling the preview."
        )
    elif missing or (best.confidence and best.confidence < 45):
        ocr_status = "PARTIAL"
        if missing:
            warnings.append("Not identified automatically: " + ", ".join(missing) + ".")
    else:
        ocr_status = "SUCCESS"

    if rotation and rotation != 0:
        warnings.append(f"Document orientation was corrected by {rotation} degrees.")

    fields["id_type"] = document_type if document_type in {
        extraction.DOC_AADHAAR,
        extraction.DOC_PAN,
        extraction.DOC_VOTER,
        extraction.DOC_DL,
        extraction.DOC_PASSPORT,
    } else "OTHER"

    _progress(progress, "EXTRACTING", 96, "Preparing extracted values for verification")
    return {
        "fields": fields,
        "ocr_status": ocr_status,
        "document_type": document_type,
        "confidence": best.confidence,
        "warnings": _dedupe(warnings),
        "raw_text": text,
        "psm": best.psm,
        "variant": best.variant,
        "rotation": rotation,
        "engine": {
            "name": "Tesseract OCR",
            "version": info.get("version", ""),
            "language": "eng",
        },
        "message": {
            "SUCCESS": "Identity fields read successfully. Verify them before saving.",
            "PARTIAL": "Some identity fields were read. Complete the missing fields manually.",
            "FAILED": "OCR could not reliably read this document. Verify and enter details manually.",
        }[ocr_status],
    }
