"""Map OCR text from Indian identity documents to visitor form fields.

This module does not invent values. Every returned value is derived from the
OCR text; when a field cannot be identified it is returned blank and the
operator must enter or correct it manually.
"""
from __future__ import annotations

import re
from datetime import date, datetime

from ..validation import (
    AADHAAR_RE,
    PAN_RE,
    VOTER_RE,
    compact_id,
    validate_verhoeff,
)

MONTHS = {
    "JAN": 1, "JANUARY": 1,
    "FEB": 2, "FEBRUARY": 2,
    "MAR": 3, "MARCH": 3,
    "APR": 4, "APRIL": 4,
    "MAY": 5,
    "JUN": 6, "JUNE": 6,
    "JUL": 7, "JULY": 7,
    "AUG": 8, "AUGUST": 8,
    "SEP": 9, "SEPT": 9, "SEPTEMBER": 9,
    "OCT": 10, "OCTOBER": 10,
    "NOV": 11, "NOVEMBER": 11,
    "DEC": 12, "DECEMBER": 12,
}

DOC_AADHAAR = "AADHAAR"
DOC_PAN = "PAN"
DOC_VOTER = "VOTER_ID"
DOC_DL = "DRIVING_LICENCE"
DOC_PASSPORT = "PASSPORT"
DOC_OTHER = "OTHER"

BLOCK_NAME_WORDS = {
    "GOVERNMENT", "GOVT", "INDIA", "AADHAAR", "AADHAR", "UNIQUE", "IDENTIFICATION",
    "AUTHORITY", "INCOME", "TAX", "DEPARTMENT", "ELECTION", "COMMISSION", "ELECTOR",
    "ELECTORS", "VOTER", "DRIVING", "LICENCE", "LICENSE", "PASSPORT", "REPUBLIC",
    "ADDRESS", "DATE", "BIRTH", "MALE", "FEMALE", "TRANSGENDER", "GENDER", "SEX",
    "FATHER", "MOTHER", "HUSBAND", "WIFE", "SIGNATURE", "BLOOD", "GROUP", "VALID",
    "ISSUE", "EXPIRY", "NATIONALITY", "PLACE", "PIN", "CODE", "MOBILE", "EMAIL",
    "CARD", "NUMBER", "PERMANENT", "ACCOUNT", "OF", "THE", "THIS", "IS", "TO",
    "HOLDER", "BENGALURU", "KARNATAKA", "MAHARASHTRA", "TAMIL", "NADU", "DELHI",
    "ROAD", "STREET", "NAGAR", "DISTRICT", "DIST", "STATE", "S/O", "W/O", "D/O", "C/O",
}

# "rn" for "m" is the usual misread of a small printed label.
NAME_LABEL_RE = re.compile(r"^(?:VISITOR\s+|FULL\s+)?NA(?:M|RN)E\s*[:\-]?\s*(.+)$", re.I)
ELECTOR_NAME_RE = re.compile(
    r"^(?:ELECTOR'?S?|VOTER'?S?)\s+NAME\s*[:\-]?\s*(.+)$", re.I
)
SURNAME_RE = re.compile(r"^SURNAME\s*[:\-]?\s*(.+)$", re.I)
GIVEN_NAME_RE = re.compile(r"^GIVEN\s+NAME?S?\s*[:\-]?\s*(.+)$", re.I)
DOB_LABEL_RE = re.compile(
    r"(?:D\.?O\.?B\.?|DATE\s+OF\s+BIRTH|BIRTH\s+DATE|जन्म\s*तिथि)\s*[:\-]?\s*(.*)$",
    re.I,
)
YEAR_LABEL_RE = re.compile(r"(?:YEAR\s+OF\s+BIRTH|BIRTH\s+YEAR)\s*[:\-]?\s*(\d{4})", re.I)
GENDER_LABEL_RE = re.compile(
    r"(?:GENDER|SEX)\s*[:\-]?\s*(MALE|FEMALE|TRANSGENDER|OTHER|M|F)\b", re.I
)
ADDRESS_LABEL_RE = re.compile(
    r"^(?:PERMANENT\s+ADDRESS|RESIDENTIAL\s+ADDRESS|ADDRESS|पता)\s*[:\-]?\s*(.*)$",
    re.I,
)
ADDRESS_FALLBACK_RE = re.compile(r"^(?:S/O|W/O|D/O|C/O)\b", re.I)

# OCR may split a number: "27/1 1/1992". A date must not start (or end) at such a
# fragment, or the rest would be read as a different, valid date (1/1/1992).
_DATE_START = r"(?<!\d)(?<!\b\d[/\-. ])(?<!\b\d\d[/\-. ])"
DATE_DMY_RE = re.compile(
    _DATE_START + r"(\d{1,2})\s*[/\-. ]\s*(\d{1,2})\s*[/\-. ]\s*(\d{4})(?!\d)"
)
DATE_YMD_RE = re.compile(
    r"(?<!\d)(\d{4})\s*[/\-. ]\s*(\d{1,2})\s*[/\-. ]\s*(\d{1,2})(?!\d|[/\-. ]\d{1,2}\b)"
)
DATE_TEXT_RE = re.compile(
    _DATE_START + r"(\d{1,2})\s*[\s\-./]*([A-Z]{3,9})\s*[\s\-./,]*(\d{4})(?!\d)", re.I
)

AADHAAR_SPACED_RE = re.compile(r"(?<!\d)([2-9]\d{3})[\s\-]?(\d{4})[\s\-]?(\d{4})(?!\d)")
VID_RE = re.compile(r"(?<!\d)\d{4}[ \-]?\d{4}[ \-]?\d{4}[ \-]?\d{4}(?!\d)|\bVID\b[^\n]*", re.I)
PAN_TOKEN_RE = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
VOTER_TOKEN_RE = re.compile(r"\b[A-Z]{3}\d{7}\b")
PASSPORT_TOKEN_RE = re.compile(r"\b[A-Z]\d{7}\b")
DL_TOKEN_RE = re.compile(r"\b[A-Z]{2}[-/ ]?\d{2}[-/ ]?\d{4}[-/ ]?\d{6,7}\b")
DL_COMPACT_RE = re.compile(r"\b[A-Z]{2}\d{13}\b")
ID_LABEL_RE = re.compile(
    r"(?:AADHAAR|AADHAR|आधार|PAN|PERMANENT\s+ACCOUNT|EPIC|ELECTOR|VOTER|DL|"
    r"DRIVING\s+LICEN[CS]E|LICEN[CS]E|PASSPORT|IDENTITY|ID\s+CARD|ID)\s*"
    r"(?:NO\.?|NUMBER|#)?\s*[:\-]?\s*([A-Z0-9][A-Z0-9 \-/]{3,25})",
    re.I,
)


def normalize_lines(text: str) -> list[str]:
    lines: list[str] = []
    for raw in (text or "").replace("\r", "\n").split("\n"):
        # A lone bar at either end is a card edge or photo border, not a letter.
        line = re.sub(r"^\s*[|\]\[}{!]+\s+|\s+[|\]\[}{!]+\s*$", "", raw)
        line = line.replace("|", "I").replace("¥", "Y").replace("_", " ")
        line = re.sub(r"[ \t]+", " ", line).strip(" \t:;.,-—")
        if line:
            lines.append(line)
    return lines


def _latin_words(value: str) -> list[str]:
    return re.findall(r"[A-Za-z][A-Za-z.'-]*", value or "")


def detect_document_type(text: str) -> str:
    upper = (text or "").upper()
    if re.search(r"AADHAAR|AADHAR|आधार", upper):
        return DOC_AADHAAR
    if "INCOME TAX" in upper or "PERMANENT ACCOUNT NUMBER" in upper:
        return DOC_PAN
    if "ELECTION COMMISSION" in upper or "ELECTOR" in upper or "VOTER" in upper:
        return DOC_VOTER
    if re.search(r"DRIVING\s*LICEN[CS]E|DRIVING\s+LICENCE", upper):
        return DOC_DL
    if "PASSPORT" in upper and ("REPUBLIC OF INDIA" in upper or "INDIAN PASSPORT" in upper):
        return DOC_PASSPORT
    if AADHAAR_SPACED_RE.search(VID_RE.sub(" ", text or "")):
        return DOC_AADHAAR
    if PAN_TOKEN_RE.search(upper):
        return DOC_PAN
    if VOTER_TOKEN_RE.search(upper):
        return DOC_VOTER
    if DL_TOKEN_RE.search(upper):
        return DOC_DL
    if PASSPORT_TOKEN_RE.search(upper):
        return DOC_PASSPORT
    return DOC_OTHER


def _clean_name(value: str) -> str:
    value = re.sub(r"\s+", " ", value or "").strip(" .,:;|-—")
    value = re.sub(r"\b(?:NAME|NAAM)\b\s*[:\-]?", "", value, flags=re.I).strip()
    value = re.sub(r"[^A-Za-z .'\-]", "", value)
    value = re.sub(r"\s+", " ", value).strip()
    words = value.split()
    # A stray lowercase letter beside a name is speckle; initials are capitals.
    while words and len(words[-1]) == 1 and words[-1].islower():
        words.pop()
    while words and len(words[0]) == 1 and words[0].islower():
        words.pop(0)
    if any(word[0].isupper() for word in words):
        # "Iyer" and "lyer" are the same glyphs in sans-serif print. A word in a
        # capitalised name cannot begin with a lowercase l.
        words = [re.sub(r"^l(?=[a-z])", "I", word) for word in words]
    value = " ".join(words)
    if not value:
        return ""
    if value.isupper():
        value = " ".join(
            part.capitalize() if len(part) > 2 else part.upper()
            for part in value.split()
        )
    return value


def _is_name_value(value: str, min_words: int = 1) -> bool:
    candidate = (value or "").strip()
    if not candidate or len(candidate) > 70:
        return False
    if any(ch.isdigit() for ch in candidate):
        return False
    words = _latin_words(candidate)
    if not (min_words <= len(words) <= 6):
        return False
    upper_words = {word.upper().strip(".'-") for word in words}
    if upper_words & BLOCK_NAME_WORDS:
        return False
    # Reject token noise such as "Iii" that has no consonant structure.
    for word in words:
        letters = re.sub(r"[^A-Za-z]", "", word).upper()
        if len(letters) >= 2 and not any(letter not in "AEIOU" for letter in letters):
            return False
    if sum(1 for word in words if len(word) >= 2) < min(1, len(words)):
        return False
    return True


def _is_name_candidate(line: str) -> bool:
    return _is_name_value(line, min_words=2)


def extract_name(lines: list[str], doc_type: str) -> str:
    # Passport-style separate surname / given name fields.
    surname = ""
    given = ""
    for line in lines:
        match = SURNAME_RE.match(line)
        if match and _is_name_value(match.group(1), min_words=1):
            surname = _clean_name(match.group(1))
        match = GIVEN_NAME_RE.match(line)
        if match and _is_name_value(match.group(1), min_words=1):
            given = _clean_name(match.group(1))
    if given and surname:
        return f"{given} {surname}".strip()
    if given:
        return given
    if surname:
        return surname

    for line in lines:
        for pattern in (ELECTOR_NAME_RE, NAME_LABEL_RE):
            match = pattern.match(line)
            if match:
                value = _clean_name(match.group(1))
                if value and _is_name_value(value, min_words=1):
                    return value

    # Without any sign of an identity document, two capitalised words are more
    # likely a poster or a notice in the background than somebody's name.
    if doc_type == DOC_OTHER and not any(
        DOB_LABEL_RE.search(line) or parse_date_string(line) for line in lines
    ):
        return ""

    # Unlabelled names (Aadhaar front, PAN, older voter cards).
    candidates: list[tuple[float, int, str]] = []
    for index, line in enumerate(lines):
        if not _is_name_candidate(line):
            continue
        score = 0.0
        if 2 <= len(_latin_words(line)) <= 4:
            score += 2
        if line.isupper():
            score += 1
        before_dob = any(DOB_LABEL_RE.search(later) for later in lines[index + 1:index + 5])
        if before_dob:
            score += 3
        if index <= max(4, len(lines) // 3):
            score += 1
        if doc_type == DOC_PAN:
            father_index = next(
                (i for i, later in enumerate(lines) if "FATHER" in later.upper()), None
            )
            if father_index is not None and index < father_index and father_index - index <= 3:
                score += 4
        if any(word in {"ROAD", "STREET", "NAGAR"} for word in line.upper().split()):
            score -= 4
        candidates.append((score, -index, _clean_name(line)))

    if not candidates:
        return ""
    candidates.sort(reverse=True)
    best_score, _, name = candidates[0]
    if best_score < 1.5:
        return ""
    return name


def _unmask_aadhaar_candidates(text: str) -> list[str]:
    candidates: list[str] = []
    # The 16-digit Virtual ID printed below the number must never supply one.
    text = VID_RE.sub(" ", text or "")
    for match in AADHAAR_SPACED_RE.finditer(text or ""):
        digits = "".join(match.groups())
        candidates.append(digits)
    # Also accept a plain 12-digit run.
    for match in re.finditer(r"(?<!\d)([2-9]\d{11})(?!\d)", text or ""):
        if match.group(1) not in candidates:
            candidates.append(match.group(1))
    return candidates


def _fix_pan_token(token: str) -> str:
    if len(token) != 10:
        return ""
    raw = token.upper()
    letters_to_digit = {"O": "0", "Q": "0", "D": "0", "I": "1", "L": "1",
                        "Z": "2", "S": "5", "B": "8", "G": "6"}
    digits_to_letter = {"0": "O", "1": "I", "2": "Z", "5": "S", "8": "B", "6": "G"}
    chars = list(raw)
    for i in range(5):
        chars[i] = digits_to_letter.get(chars[i], chars[i])
    for i in range(5, 9):
        chars[i] = letters_to_digit.get(chars[i], chars[i])
    chars[9] = digits_to_letter.get(chars[9], chars[9])
    candidate = "".join(chars)
    return candidate if PAN_RE.match(candidate) else ""


def extract_id_number(
    text: str, lines: list[str], doc_type: str
) -> tuple[str, str, list[str]]:
    """Return (canonical_id, detected_id_type, warnings)."""
    upper = (text or "").upper()
    warnings: list[str] = []

    if doc_type == DOC_AADHAAR:
        candidates = _unmask_aadhaar_candidates(text)
        for candidate in candidates:
            if validate_verhoeff(candidate):
                return candidate, DOC_AADHAAR, warnings
        if candidates:
            warnings.append(
                "Aadhaar checksum could not be verified; check the 12-digit number carefully."
            )
            return candidates[0], DOC_AADHAAR, warnings

    if doc_type == DOC_PAN:
        match = PAN_TOKEN_RE.search(upper)
        if match:
            return match.group(0), DOC_PAN, warnings
        for token in re.findall(r"\b[A-Z0-9]{10}\b", upper):
            fixed = _fix_pan_token(token)
            if fixed:
                warnings.append("Some PAN characters were corrected from OCR look-alikes; verify them.")
                return fixed, DOC_PAN, warnings

    if doc_type == DOC_VOTER:
        match = VOTER_TOKEN_RE.search(upper)
        if match:
            return match.group(0), DOC_VOTER, warnings

    if doc_type == DOC_DL:
        match = DL_TOKEN_RE.search(upper) or DL_COMPACT_RE.search(upper)
        if match:
            return compact_id(match.group(0)), DOC_DL, warnings

    if doc_type == DOC_PASSPORT:
        match = PASSPORT_TOKEN_RE.search(upper)
        if match:
            return match.group(0), DOC_PASSPORT, warnings

    if doc_type == DOC_AADHAAR:
        # Anything but a full 12-digit number here is a VID or a partial read.
        return "", DOC_AADHAAR, warnings

    # Label-driven fallback for less common documents.
    for line in lines:
        match = ID_LABEL_RE.search(line)
        if not match:
            continue
        token = compact_id(match.group(1))
        token = re.sub(r"[^A-Z0-9]", "", token)
        if len(token) < 4:
            continue
        if AADHAAR_RE.match(token):
            return token, DOC_AADHAAR, warnings
        if PAN_RE.match(token):
            return token, DOC_PAN, warnings
        if VOTER_RE.match(token):
            return token, DOC_VOTER, warnings
        if len(token) >= 6 and any(ch.isdigit() for ch in token):
            return token, DOC_OTHER, warnings

    return "", doc_type if doc_type != DOC_OTHER else DOC_OTHER, warnings


def _parse_date_parts(year: int, month: int, day: int) -> date | None:
    try:
        value = date(year, month, day)
    except ValueError:
        return None
    if value > date.today() or value.year < 1900:
        return None
    return value


def parse_date_string(value: str) -> date | None:
    value = (value or "").strip()
    match = DATE_YMD_RE.search(value)
    if match:
        parsed = _parse_date_parts(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        if parsed:
            return parsed
    match = DATE_DMY_RE.search(value)
    if match:
        first, second, year = int(match.group(1)), int(match.group(2)), int(match.group(3))
        # Indian documents conventionally print DD/MM/YYYY.
        if first > 12 and second <= 12:
            return _parse_date_parts(year, second, first)
        if second > 12 and first <= 12:
            return _parse_date_parts(year, first, second)
        return _parse_date_parts(year, second, first)
    match = DATE_TEXT_RE.search(value)
    if match:
        day = int(match.group(1))
        month = MONTHS.get(match.group(2).upper())
        year = int(match.group(3))
        if month:
            return _parse_date_parts(year, month, day)
    return None


def extract_date_of_birth(text: str, lines: list[str]) -> tuple[date | None, list[str]]:
    warnings: list[str] = []

    for index, line in enumerate(lines):
        match = DOB_LABEL_RE.search(line)
        if not match:
            continue
        parsed = parse_date_string(match.group(1))
        if not parsed and index + 1 < len(lines):
            parsed = parse_date_string(lines[index + 1])
        if parsed:
            return parsed, warnings
        year_match = YEAR_LABEL_RE.search(line) or YEAR_LABEL_RE.search(text or "")
        if year_match:
            warnings.append(
                "Only the birth year was printed. Enter the full date of birth manually."
            )
            return None, warnings

    # Fallback: choose the earliest plausible date, ignoring issue/expiry dates.
    dates: list[date] = []
    for match in DATE_DMY_RE.finditer(text or ""):
        context = (text or "")[max(0, match.start() - 30): match.start()].upper()
        if any(word in context for word in ("ISSUE", "EXPIRY", "VALID", "VALID UPTO")):
            continue
        parsed = parse_date_string(match.group(0))
        if parsed and date.today().year - parsed.year <= 120:
            dates.append(parsed)
    if dates:
        warnings.append("Date of birth was inferred without a clear label; please verify it.")
        return min(dates), warnings
    return None, warnings


def extract_gender(text: str, lines: list[str]) -> str:
    for line in lines:
        match = GENDER_LABEL_RE.search(line)
        if match:
            return _normalise_gender(match.group(1))
    for line in lines:
        stripped = line.strip().upper()
        if stripped in {"MALE", "FEMALE", "TRANSGENDER", "OTHER"}:
            return _normalise_gender(stripped)
    upper = (text or "").upper()
    if re.search(r"\bTRANSGENDER\b", upper):
        return "TRANSGENDER"
    if re.search(r"\bFEMALE\b", upper):
        return "FEMALE"
    if re.search(r"\bMALE\b", upper):
        return "MALE"
    return ""


def _normalise_gender(value: str) -> str:
    value = (value or "").strip().upper()
    if value in {"M", "MALE"}:
        return "MALE"
    if value in {"F", "FEMALE"}:
        return "FEMALE"
    if value in {"TRANSGENDER", "OTHER"}:
        return value
    return ""


def _is_address_stop(line: str) -> bool:
    upper = line.upper().strip()
    if not upper:
        return True
    stop_prefixes = (
        "AADHAAR", "AADHAR", "VID", "DOB", "DATE OF BIRTH", "GENDER", "SEX",
        "MOBILE", "PHONE", "EMAIL", "SIGNATURE", "BLOOD GROUP", "VALID",
        "ISSUE", "EXPIRY", "AUTHORITY", "PASSPORT NO", "PAN", "EPIC",
        "ELECTOR", "ELECTION", "DRIVING LICENCE", "DRIVING LICENSE",
        "INCOME TAX", "GOVERNMENT OF INDIA", "REPUBLIC OF INDIA",
    )
    return upper.startswith(stop_prefixes)


def _clean_address(parts: list[str]) -> str:
    cleaned: list[str] = []
    for part in parts:
        part = re.sub(r"\s+", " ", part).strip(" ,.;:|-—")
        if part and part not in cleaned:
            cleaned.append(part)
    return ", ".join(cleaned)


def extract_address(lines: list[str]) -> str:
    for index, line in enumerate(lines):
        match = ADDRESS_LABEL_RE.match(line)
        if not match:
            continue
        parts = [match.group(1)] if match.group(1).strip() else []
        for following in lines[index + 1: index + 9]:
            if _is_address_stop(following):
                break
            parts.append(following)
            if re.search(r"\b\d{6}\b", following):
                break
        address = _clean_address(parts)
        if len(address) >= 6:
            return address

    for index, line in enumerate(lines):
        if not ADDRESS_FALLBACK_RE.match(line):
            continue
        parts = []
        for following in lines[index: index + 8]:
            if _is_address_stop(following) and following != line:
                break
            parts.append(following)
            if re.search(r"\b\d{6}\b", following):
                break
        address = _clean_address(parts)
        if len(address) >= 8:
            return address
    return ""


def missing_field_warnings(fields: dict) -> list[str]:
    messages = (
        ("visitor_name", "Visitor name could not be identified automatically."),
        ("id_number", "ID number could not be identified automatically."),
        ("date_of_birth", "Date of birth was not available or not legible."),
        ("address", "Address was not available on the scanned side of the document."),
    )
    return [message for key, message in messages if not fields.get(key)]


def extract_identity_fields(text: str, document_type: str | None = None) -> dict:
    lines = normalize_lines(text)
    doc_type = document_type or detect_document_type(text)
    warnings: list[str] = []

    name = extract_name(lines, doc_type)
    id_number, id_type, id_warnings = extract_id_number(text, lines, doc_type)
    warnings.extend(id_warnings)
    dob, dob_warnings = extract_date_of_birth(text, lines)
    warnings.extend(dob_warnings)
    fields = {
        "visitor_name": name,
        "id_type": id_type,
        "id_number": id_number,
        "date_of_birth": dob.isoformat() if dob else "",
        "gender": extract_gender(text, lines),
        "address": extract_address(lines),
    }
    return {
        "fields": fields,
        "document_type": doc_type,
        "warnings": warnings + missing_field_warnings(fields),
    }
