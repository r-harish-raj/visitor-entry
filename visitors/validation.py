"""Normalisation and validation shared by forms, OCR extraction and admin."""
from __future__ import annotations

import re

from django.core.exceptions import ValidationError

from .verhoeff import validate_verhoeff

AADHAAR_RE = re.compile(r"^[2-9]\d{11}$")
PAN_RE = re.compile(r"^[A-Z]{5}\d{4}[A-Z]$")
VOTER_RE = re.compile(r"^[A-Z]{3}\d{7}$")
PASSPORT_RE = re.compile(r"^[A-Z]\d{7}$")
DL_RE = re.compile(r"^[A-Z]{2}\d{13}$")
DL_ALT_RE = re.compile(r"^[A-Z]{2}[-/]?\d{2}[-/]?\d{4}[-/]?\d{6,7}$")

PHONE_RE = re.compile(r"^\d{10}$")


def compact_id(value: str) -> str:
    return re.sub(r"[\s\-/]", "", (value or "")).upper()


def normalize_contact_number(raw: str) -> str:
    digits = re.sub(r"\D", "", (raw or "").strip())
    if digits.startswith("0091"):
        digits = digits[4:]
    elif digits.startswith("91") and len(digits) == 12:
        digits = digits[2:]
    elif digits.startswith("0") and len(digits) == 11:
        digits = digits[1:]
    if not PHONE_RE.match(digits):
        raise ValidationError("Enter a valid 10-digit Indian mobile number.")
    if digits[0] not in "6789":
        raise ValidationError("Enter a valid Indian mobile number starting with 6, 7, 8 or 9.")
    return digits


def normalize_id_number(raw: str, id_type: str, *, strict: bool = True) -> str:
    """Return a canonical ID value or raise ValidationError.

    ``strict=False`` is used while mapping OCR candidates so that a partially
    read number can still be shown to the operator for correction. The form
    always uses strict validation before saving.
    """
    compact = compact_id(raw)
    if not compact:
        raise ValidationError("ID number is required.")

    if id_type == "AADHAAR":
        digits = re.sub(r"\D", "", compact)
        if not AADHAAR_RE.match(digits):
            raise ValidationError("Aadhaar must be a 12-digit number starting with 2-9.")
        if strict and not validate_verhoeff(digits):
            raise ValidationError(
                "Aadhaar checksum is invalid. Re-check the number on the ID card."
            )
        return digits

    if id_type == "PAN":
        if not PAN_RE.match(compact):
            raise ValidationError("PAN must be in the format ABCDE1234F.")
        return compact

    if id_type == "VOTER_ID":
        if not VOTER_RE.match(compact):
            raise ValidationError("Voter ID must be 3 letters followed by 7 digits.")
        return compact

    if id_type == "DRIVING_LICENCE":
        if len(compact) < 8 or len(compact) > 20:
            raise ValidationError("Driving licence number must be 8-20 characters.")
        if not re.match(r"^[A-Z0-9]+$", compact):
            raise ValidationError("Driving licence may contain only letters and digits.")
        if len(re.findall(r"[A-Z]", compact)) < 2 or len(re.findall(r"\d", compact)) < 6:
            raise ValidationError("Driving licence number does not look valid.")
        return compact

    if id_type == "PASSPORT":
        if not PASSPORT_RE.match(compact):
            raise ValidationError("Passport number must be a letter followed by 7 digits.")
        return compact

    if not re.match(r"^[A-Z0-9][A-Z0-9\-/]{2,39}$", compact):
        raise ValidationError(
            "ID number must be 3-40 letters, digits, hyphens or slashes."
        )
    return compact


def mask_identifier(value: str) -> str:
    """Mask an identity number for listing screens."""
    if not value:
        return ""
    compact = compact_id(value)
    if not compact:
        return ""
    if AADHAAR_RE.match(compact):
        return f"XXXX XXXX {compact[-4:]}"
    if PAN_RE.match(compact):
        return f"XXXXX{compact[5:9]}X"
    keep = min(4, len(compact))
    return ("X" * (len(compact) - keep)) + compact[-keep:]
