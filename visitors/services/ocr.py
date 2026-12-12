"""End-to-end OCR orchestration: orientation, enhancement, OCR, field mapping."""
from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass

from django.conf import settings
from PIL import Image

from ..validation import validate_verhoeff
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


@dataclass
class _Candidate:
    value: str
    confidence: float
    line: ocr_engine.OcrLine | None
    variant: str


# Characters allowed when one line is re-read on its own.
_DIGITS = "0123456789"
_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_FIELD_LABELS = {
    "visitor_name": "Visitor name",
    "id_number": "ID number",
    "date_of_birth": "Date of birth",
    "gender": "Gender",
    "address": "Address",
}


def _compact(value: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (value or "").upper())


def _canonical(field: str, value: str) -> str:
    if field == "visitor_name":
        # "l" and "I" share a glyph, so that difference is not a disagreement.
        return _compact(value).replace("L", "I")
    return re.sub(r"\s+", " ", value or "").strip().upper()


def _locate(field: str, value: str, result) -> tuple[float, ocr_engine.OcrLine | None]:
    """Find the words behind a value; return their weakest confidence and line."""
    if field == "date_of_birth":
        for line in result.lines:
            parsed = extraction.parse_date_string(line.text)
            if parsed and parsed.isoformat() == value:
                scores = [conf for word, conf in line.words if re.search(r"\d", word)]
                return min(scores, default=0.0), line
        return 0.0, None

    wanted = _compact(value)
    if field == "address":
        scores = [
            conf for line in result.lines for word, conf in line.words
            if len(_compact(word)) > 1 and _compact(word) in wanted
        ]
        return (sum(scores) / len(scores) if scores else 0.0), None

    wanted = _canonical(field, value) if field == "visitor_name" else wanted
    plain = (lambda text: _canonical(field, text)) if field == "visitor_name" else _compact
    for line in result.lines:
        if wanted not in plain(line.text):
            continue
        scores = [conf for word, conf in line.words if plain(word) and plain(word) in wanted]
        if scores:
            return min(scores), line
    return 0.0, None


def _reread(field: str, document_type: str, line, variants: dict) -> list[str]:
    """Read a disputed line again on its own, once per rendition."""
    if field == "id_number":
        digits_only = document_type == extraction.DOC_AADHAAR
        whitelist = _DIGITS if digits_only else _LETTERS + _DIGITS + "/-:"
    else:
        whitelist = ""
    values = []
    for image in variants.values():
        text = ocr_engine.read_line(image, line.box, whitelist).text
        lines = extraction.normalize_lines(text)
        if field == "id_number":
            value = extraction.extract_id_number(text, lines, document_type)[0]
        elif field == "date_of_birth":
            parsed = extraction.parse_date_string(text)
            value = parsed.isoformat() if parsed else ""
        else:
            value = extraction.extract_name(lines, document_type)
        if value:
            values.append(value)
    return values


def _resolve(field: str, document_type: str, candidates: list[_Candidate],
             variants: dict) -> tuple[str, str]:
    """Return (value, warning). Uncertain readings are left blank on purpose."""
    if not candidates:
        return "", ""
    label = _FIELD_LABELS[field]
    minimum = float(settings.OCR_MIN_CONFIDENCE)
    checksum = field == "id_number" and document_type == extraction.DOC_AADHAAR
    strongest = max(candidates, key=lambda item: item.confidence)

    if checksum:
        for item in candidates:
            if validate_verhoeff(item.value) and item.confidence >= minimum:
                return item.value, ""

    votes = Counter(_canonical(field, item.value) for item in candidates)
    values = {_canonical(field, item.value): item.value for item in candidates}
    agreed = votes.most_common(1)[0][1] >= 2 and strongest.confidence >= minimum
    confident_alone = len(candidates) == 1 and strongest.confidence >= 80

    if field in {"visitor_name", "id_number", "date_of_birth"} and (
        checksum or not (agreed or confident_alone)
    ):
        seen_boxes = set()
        for item in candidates:
            if item.line is None or item.line.box in seen_boxes:
                continue
            seen_boxes.add(item.line.box)
            for value in _reread(field, document_type, item.line, variants):
                key = _canonical(field, value)
                votes[key] += 1
                values.setdefault(key, value)
        if checksum:
            valid = [key for key, _ in votes.most_common() if validate_verhoeff(key)]
            # One in ten random numbers passes the checksum, so a faint reading also
            # needs a second reading of the same digits.
            if valid and (strongest.confidence >= minimum or votes[valid[0]] >= 2):
                return values[valid[0]], ""
            return "", (
                "An Aadhaar number was seen but its checksum did not verify, so it was left "
                "blank. Enter it from the card or retake the photo."
            )

    ranked = votes.most_common(2)
    clear_winner = len(ranked) == 1 or ranked[0][1] > ranked[1][1]
    if ranked[0][1] >= 2 and clear_winner and strongest.confidence >= minimum:
        return values[ranked[0][0]], ""
    if confident_alone:
        return strongest.value, ""
    if len(candidates) == 1 and strongest.confidence >= max(70.0, minimum):
        return strongest.value, f"{label} was read only once; check it against the document."
    if field == "address" and strongest.confidence >= max(60.0, minimum):
        # Two page modes rarely break a long address identically.
        return strongest.value, ""
    return "", f"{label} was not clear enough to read reliably and was left blank."


def _merge_reads(reads: list, variants: dict) -> dict:
    """Combine independent reads into one set of cross-checked fields."""
    detected = [extraction.detect_document_type(read.text) for read in reads]
    document_type = next((kind for kind in detected if kind != extraction.DOC_OTHER), detected[0])
    extracted = [extraction.extract_identity_fields(read.text, document_type) for read in reads]

    fields: dict[str, str] = {}
    warnings: list[str] = []
    for name in _FIELD_LABELS:
        candidates = []
        for read, data in zip(reads, extracted):
            value = data["fields"].get(name)
            if value:
                confidence, line = _locate(name, value, read)
                candidates.append(_Candidate(value, confidence, line, read.variant))
        fields[name], warning = _resolve(name, document_type, candidates, variants)
        if warning:
            warnings.append(warning)

    fields["id_type"] = next(
        (data["fields"]["id_type"] for data in extracted
         if data["fields"]["id_number"] and data["fields"]["id_number"] == fields["id_number"]),
        document_type,
    )
    notes = [
        note for data in extracted for note in data["warnings"]
        if note not in extraction.missing_field_warnings({}) and "checksum" not in note
    ]
    if document_type == extraction.DOC_PAN and re.search(r"[OQ]", fields["id_number"]):
        # PAN has no public checksum, so this look-alike pair cannot be verified.
        warnings.append("The PAN contains O or Q, which look alike; check it against the card.")
    explained = " ".join(warnings)
    for name, note in zip(
        ("visitor_name", "id_number", "date_of_birth", "address"),
        extraction.missing_field_warnings({}),
    ):
        if not fields[name] and _FIELD_LABELS[name] not in explained:
            notes.append(note)
    return {"fields": fields, "document_type": document_type, "warnings": warnings + notes}


def _is_weak(reads: list) -> bool:
    return reads[0].confidence < 55 or len(reads[0].text) < 20


def process_document(image_path: str, progress=None, quad=None) -> dict:
    """Run the real OCR pipeline and return mapped fields plus quality status."""
    info = ocr_engine.engine_info()
    if not info["available"]:
        raise ocr_engine.OCRUnavailable(info["error"])

    _progress(progress, "PREPROCESSING", 12, "Straightening and enhancing the document")
    document = preprocess.isolate_document(preprocess.load_image(image_path), quad)
    variants = preprocess.prepare_document(document)

    _progress(progress, "OCR", 55, "Reading text from the identity document")
    reads = ocr_engine.read_document(variants)
    rotation = 0
    if _is_weak(reads):
        # Only an unreadable first pass suggests a turned document; Tesseract's
        # orientation check misjudges short, clean cards too often to run first.
        rotation = ocr_engine.detect_orientation(Image.fromarray(document))
        if rotation:
            turned = preprocess.prepare_document(document, rotation)
            turned_reads = ocr_engine.read_document(turned)
            if ocr_engine.score(turned_reads[0]) > ocr_engine.score(reads[0]):
                variants, reads = turned, turned_reads
            else:
                rotation = 0

    best = reads[0]
    text = (best.text or "").strip()

    _progress(progress, "EXTRACTING", 86, "Mapping extracted text to visitor fields")
    extracted = _merge_reads(reads, variants)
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
