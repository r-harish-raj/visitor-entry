"""Safe QR decoding and field extraction for supported Mill Gate identity payloads."""
from __future__ import annotations

import json
import re
import io
from datetime import date, datetime

import cv2
import numpy as np
from django.core.exceptions import ValidationError
from PIL import Image, ImageOps, UnidentifiedImageError

from ..models import VisitorEntry
from ..validation import normalize_id_number

MAX_QR_PAYLOAD_CHARS = 8192
SUPPORTED_FORMAT = "millgate.identity.v1"
FIELD_KEYS = (
    "visitor_name",
    "id_type",
    "id_number",
    "date_of_birth",
    "gender",
    "address",
)
FIELD_LABELS = {
    "visitor_name": "Full name",
    "id_type": "ID type",
    "id_number": "ID number",
    "date_of_birth": "Date of birth",
    "gender": "Gender",
    "address": "Address",
}
ID_TYPES = {value for value, _label in VisitorEntry.IdType.choices}
GENDERS = {value for value, _label in VisitorEntry.Gender.choices}


class QrPayloadError(ValueError):
    def __init__(self, message: str, code: str = "QR_DATA_INVALID", status: int = 400):
        super().__init__(message)
        self.code = code
        self.status = status


def _reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise QrPayloadError("The QR data contains duplicate fields.")
        result[key] = value
    return result


def _safe_string(value, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = "".join(char for char in value if char >= " " and char != "\x7f")
    return re.sub(r"\s+", " ", cleaned).strip()[:limit]


def _parse_date(value: str) -> str:
    for pattern in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            parsed = datetime.strptime(value, pattern).date()
        except ValueError:
            continue
        today = date.today()
        if parsed > today or parsed < date(today.year - 120, today.month, min(today.day, 28)):
            return ""
        return parsed.isoformat()
    return ""


def _extract_fields(raw_fields: dict) -> tuple[dict, list[str]]:
    fields = {key: "" for key in FIELD_KEYS}
    warnings: list[str] = []

    name = _safe_string(raw_fields.get("visitor_name"), 150)
    if name:
        if (
            not re.fullmatch(r"[A-Za-z\u0900-\u097F .'-]+", name)
            or not re.search(r"[A-Za-z\u0900-\u097F]{2}", name)
        ):
            warnings.append("The QR full name did not pass validation and was left blank.")
        else:
            fields["visitor_name"] = name

    raw_id_type = _safe_string(raw_fields.get("id_type"), 30).upper()
    raw_id_type = {
        "DRIVING LICENSE": "DRIVING_LICENCE",
        "DRIVING_LICENSE": "DRIVING_LICENCE",
        "VOTER": "VOTER_ID",
        "EPIC": "VOTER_ID",
    }.get(raw_id_type, raw_id_type)
    if raw_id_type in ID_TYPES:
        fields["id_type"] = raw_id_type

    raw_id = _safe_string(raw_fields.get("id_number"), 80)
    if raw_id:
        if not fields["id_type"]:
            warnings.append("The QR ID number had no supported ID type and was left blank.")
        else:
            try:
                fields["id_number"] = normalize_id_number(
                    raw_id, fields["id_type"], strict=True
                )
            except ValidationError:
                warnings.append("The QR ID number did not pass validation and was left blank.")
                fields["id_type"] = ""

    raw_dob = _safe_string(raw_fields.get("date_of_birth"), 32)
    if raw_dob:
        fields["date_of_birth"] = _parse_date(raw_dob)
        if not fields["date_of_birth"]:
            warnings.append("The QR date of birth did not pass validation and was left blank.")

    raw_gender = _safe_string(raw_fields.get("gender"), 24).upper()
    gender_aliases = {"M": "MALE", "F": "FEMALE", "T": "TRANSGENDER"}
    raw_gender = gender_aliases.get(raw_gender, raw_gender)
    if raw_gender in GENDERS:
        fields["gender"] = raw_gender
    elif raw_gender:
        warnings.append("The QR gender value was not recognized and was left blank.")

    address = _safe_string(raw_fields.get("address"), 500)
    if address:
        fields["address"] = address

    unknown_keys = set(raw_fields) - set(FIELD_KEYS)
    if unknown_keys:
        warnings.append("Unrecognized QR fields were ignored.")
    return fields, warnings


def parse_payload(payload: str) -> dict:
    """Parse only the explicitly supported JSON schema; never follow URLs or code."""
    if not isinstance(payload, str) or not payload.strip():
        raise QrPayloadError("No QR payload was received.", "QR_DATA_INVALID")
    payload = payload.strip()
    if len(payload) > MAX_QR_PAYLOAD_CHARS:
        raise QrPayloadError("The QR payload is too large.", "QR_PAYLOAD_TOO_LARGE", 413)

    protected_hint = re.search(
        r"^(?:AADHAAR|AADHAR|UIDAI)(?:\s+(?:SECURE|QR|ENCRYPTED))?\b|\bSECURE\s*QR\b",
        payload,
        re.I,
    )
    if protected_hint:
        return {
            "status": "UNSUPPORTED_FORMAT",
            "format": "PROTECTED_ID_QR",
            "fields": {key: "" for key in FIELD_KEYS},
            "warnings": [
                "This appears to be a protected identity QR. Its security is not bypassed; "
                "use the authorized verification method or scan the printed text with OCR."
            ],
        }

    try:
        data = json.loads(payload, object_pairs_hook=_reject_duplicate_keys)
    except QrPayloadError:
        raise
    except (json.JSONDecodeError, RecursionError):
        return {
            "status": "UNSUPPORTED_FORMAT",
            "format": "UNKNOWN",
            "fields": {key: "" for key in FIELD_KEYS},
            "warnings": [
                "This QR format is not supported. Use OCR scan or enter details manually."
            ],
        }

    if not isinstance(data, dict) or data.get("format") != SUPPORTED_FORMAT:
        return {
            "status": "UNSUPPORTED_FORMAT",
            "format": "UNKNOWN",
            "fields": {key: "" for key in FIELD_KEYS},
            "warnings": [
                "This QR format is not supported. Use OCR scan or enter details manually."
            ],
        }

    raw_fields = data.get("fields")
    if not isinstance(raw_fields, dict):
        raise QrPayloadError("The supported QR payload must contain a fields object.")
    fields, warnings = _extract_fields(raw_fields)
    found = any(fields.values())
    if found:
        warnings.insert(
            0,
            "Decoded QR content is unverified. Confirm every field against the physical ID.",
        )
    return {
        "status": "DECODED" if found else "INVALID",
        "format": SUPPORTED_FORMAT,
        "fields": fields,
        "warnings": warnings or ([] if found else ["The QR payload contains no usable identity fields."]),
    }


def decode_image(image_bytes: bytes) -> dict:
    """Decode QR content from one captured camera frame using OpenCV."""
    try:
        with Image.open(io.BytesIO(image_bytes)) as probe:
            probe.verify()
        with Image.open(io.BytesIO(image_bytes)) as image:
            image = ImageOps.exif_transpose(image)
            width, height = image.size
            if width < 64 or height < 64 or width * height > 40_000_000:
                raise QrPayloadError("The QR scan image dimensions are not supported.", "QR_SCAN_FAILED", 422)
    except QrPayloadError:
        raise
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise QrPayloadError("The QR scan image could not be read.", "QR_SCAN_FAILED") from exc

    encoded = np.frombuffer(image_bytes, dtype=np.uint8)
    image = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
    if image is None or image.size == 0:
        raise QrPayloadError("The QR scan image could not be read.", "QR_SCAN_FAILED")
    if image.shape[0] * image.shape[1] > 40_000_000:
        raise QrPayloadError("The QR scan image is too large.", "QR_SCAN_FAILED", 413)

    detector = cv2.QRCodeDetector()
    try:
        payload, points, _straight = detector.detectAndDecode(image)
    except cv2.error as exc:
        raise QrPayloadError("OpenCV could not decode this QR image.", "QR_SCAN_FAILED") from exc
    if points is None or not payload:
        return {
            "status": "NOT_FOUND",
            "format": "",
            "fields": {key: "" for key in FIELD_KEYS},
            "warnings": ["No readable QR code was found. Try again or use OCR scan."],
        }
    result = parse_payload(payload)
    corners = np.asarray(points, dtype=np.float32).reshape(-1, 2)
    left = float(np.clip(corners[:, 0].min() / width, 0, 1))
    top = float(np.clip(corners[:, 1].min() / height, 0, 1))
    right = float(np.clip(corners[:, 0].max() / width, 0, 1))
    bottom = float(np.clip(corners[:, 1].max() / height, 0, 1))
    result["bounds"] = {
        "left": round(left, 4),
        "top": round(top, 4),
        "width": round(max(0, right - left), 4),
        "height": round(max(0, bottom - top), 4),
    }
    return result


def _canonical(field: str, value: str) -> str:
    value = re.sub(r"\s+", " ", str(value or "")).strip()
    if field in {"id_type", "id_number", "gender"}:
        return re.sub(r"[\s\-/]", "", value).upper()
    return value.casefold()


def combine_fields(qr_result: dict | None, ocr_result: dict) -> tuple[dict, list[dict]]:
    """Merge non-conflicting sources and leave conflicting fields for operator input."""
    qr_fields = (qr_result or {}).get("fields") or {}
    ocr_fields = ocr_result.get("fields") or {}
    combined = {key: "" for key in FIELD_KEYS}
    conflicts: list[dict] = []
    for key in FIELD_KEYS:
        qr_value = str(qr_fields.get(key) or "").strip()
        ocr_value = str(ocr_fields.get(key) or "").strip()
        if qr_value and ocr_value and _canonical(key, qr_value) != _canonical(key, ocr_value):
            conflicts.append({
                "field": key,
                "label": FIELD_LABELS[key],
                "qr_value": qr_value,
                "ocr_value": ocr_value,
            })
            continue
        combined[key] = qr_value or ocr_value
    return combined, conflicts
