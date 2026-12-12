"""Verhoeff checksum used by Aadhaar numbers.

Aadhaar's 12th digit is a Verhoeff check digit. Validating it catches most OCR
digit errors before a record is saved.
"""
from __future__ import annotations

VERHOEFF_D = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 2, 3, 4, 0, 6, 7, 8, 9, 5),
    (2, 3, 4, 0, 1, 7, 8, 9, 5, 6),
    (3, 4, 0, 1, 2, 8, 9, 5, 6, 7),
    (4, 0, 1, 2, 3, 9, 5, 6, 7, 8),
    (5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
    (6, 5, 9, 8, 7, 1, 0, 4, 3, 2),
    (7, 6, 5, 9, 8, 2, 1, 0, 4, 3),
    (8, 7, 6, 5, 9, 3, 2, 1, 0, 4),
    (9, 8, 7, 6, 5, 4, 3, 2, 1, 0),
)
VERHOEFF_P = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 5, 7, 6, 2, 8, 3, 0, 9, 4),
    (5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
    (8, 9, 1, 6, 0, 4, 3, 5, 2, 7),
    (9, 4, 5, 3, 1, 2, 6, 8, 7, 0),
    (4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
    (2, 7, 9, 3, 8, 0, 6, 4, 1, 5),
    (7, 0, 4, 6, 9, 1, 3, 2, 5, 8),
)
VERHOEFF_INV = (0, 4, 3, 2, 1, 5, 6, 7, 8, 9)


def validate_verhoeff(number: str) -> bool:
    digits = "".join(ch for ch in str(number) if ch.isdigit())
    if not digits:
        return False
    checksum = 0
    for index, char in enumerate(reversed(digits)):
        checksum = VERHOEFF_D[checksum][VERHOEFF_P[index % 8][int(char)]]
    return checksum == 0


def verhoeff_checksum(number_without_check_digit: str) -> str:
    """Return the check digit for a numeric payload (used by tests/tools)."""
    digits = "".join(ch for ch in str(number_without_check_digit) if ch.isdigit())
    checksum = 0
    for index, char in enumerate(reversed(digits)):
        checksum = VERHOEFF_D[checksum][VERHOEFF_P[(index + 1) % 8][int(char)]]
    return str(VERHOEFF_INV[checksum])
