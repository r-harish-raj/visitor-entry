"""Field-level encryption for personally identifiable visitor information."""
from __future__ import annotations

from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

_FERNET_PREFIX = "gAAAAA"


def is_encrypted(value: object) -> bool:
    return isinstance(value, str) and value.startswith(_FERNET_PREFIX) and len(value) > 80


@lru_cache(maxsize=1)
def _fernet() -> Fernet:
    key = getattr(settings, "FIELD_ENCRYPTION_KEY", "")
    if not key:
        raise ImproperlyConfigured(
            "FIELD_ENCRYPTION_KEY is not configured. Set it in the environment "
            "or let the application create instance/field-encryption.key."
        )
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, TypeError) as exc:
        raise ImproperlyConfigured(
            "FIELD_ENCRYPTION_KEY is not a valid Fernet key."
        ) from exc


def encrypt_value(value):
    if value is None or value == "":
        return value
    if is_encrypted(value):
        return value
    return _fernet().encrypt(str(value).encode("utf-8")).decode("ascii")


def decrypt_value(value):
    if value is None or value == "":
        return value
    if not is_encrypted(value):
        # Tolerate plaintext legacy rows instead of making the app unusable.
        return value
    try:
        return _fernet().decrypt(value.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise ImproperlyConfigured(
            "A stored visitor field cannot be decrypted. The "
            "FIELD_ENCRYPTION_KEY does not match the key used to save it. "
            "Restore the correct key from backup; do not overwrite the key."
        ) from exc
