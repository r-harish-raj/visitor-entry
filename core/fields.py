"""Django model fields that encrypt values at rest."""
from __future__ import annotations

from django.db import models

from .encryption import decrypt_value, encrypt_value


class EncryptedCharField(models.CharField):
    """A CharField whose value is Fernet-encrypted before it reaches the DB."""

    description = "Fernet-encrypted character field"

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("max_length", 512)
        super().__init__(*args, **kwargs)

    def deconstruct(self):
        name, path, args, kwargs = super().deconstruct()
        return name, path, args, kwargs

    def from_db_value(self, value, expression, connection):
        return decrypt_value(value)

    def to_python(self, value):
        if value is None:
            return value
        return decrypt_value(str(value))

    def get_prep_value(self, value):
        return encrypt_value(super().get_prep_value(value))

    def get_db_prep_value(self, value, connection, prepared=False):
        if not prepared:
            value = self.get_prep_value(value)
        return value

    def value_to_string(self, obj):
        # dumpdata must not write plaintext identity data.
        return self.get_prep_value(self.value_from_object(obj)) or ""


class EncryptedTextField(models.TextField):
    """A TextField whose value is Fernet-encrypted before it reaches the DB."""

    description = "Fernet-encrypted text field"

    def from_db_value(self, value, expression, connection):
        return decrypt_value(value)

    def to_python(self, value):
        if value is None:
            return value
        return decrypt_value(str(value))

    def get_prep_value(self, value):
        return encrypt_value(super().get_prep_value(value))

    def get_db_prep_value(self, value, connection, prepared=False):
        if not prepared:
            value = self.get_prep_value(value)
        return value

    def value_to_string(self, obj):
        return self.get_prep_value(self.value_from_object(obj)) or ""
