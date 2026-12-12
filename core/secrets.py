"""Local secret generation and storage.

The gate PC is a single-machine deployment. Secrets are kept in the
``instance`` directory (git-ignored, outside the database) so they survive
restarts and can be backed up independently from the visitor database.

Environment variables always take precedence, which allows a deployment to
use a supervised secret store instead of files.
"""
from __future__ import annotations

import os
import secrets
from pathlib import Path

from cryptography.fernet import Fernet


def instance_dir(base_dir: Path) -> Path:
    configured = os.environ.get("MILLGATE_INSTANCE_DIR")
    path = Path(configured) if configured else Path(base_dir) / "instance"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _read_or_create(path: Path, generator) -> str:
    if path.exists():
        value = path.read_text(encoding="utf-8").strip()
        if value:
            return value
    value = generator()
    path.write_text(value, encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        # Windows ACLs are managed by the installer/service account.
        pass
    return value


def get_secret_key(base_dir: Path) -> str:
    """Return a persistent Django SECRET_KEY."""
    env = os.environ.get("SECRET_KEY", "").strip()
    if env:
        return env
    return _read_or_create(
        instance_dir(base_dir) / "django.secret.key",
        lambda: secrets.token_urlsafe(64),
    )


def get_field_encryption_key(base_dir: Path) -> str:
    """Return a persistent Fernet key used for visitor identity fields."""
    env = os.environ.get("FIELD_ENCRYPTION_KEY", "").strip()
    if env:
        return env
    return _read_or_create(
        instance_dir(base_dir) / "field-encryption.key",
        lambda: Fernet.generate_key().decode("ascii"),
    )


def get_scanner_token(base_dir: Path) -> str:
    """Shared bearer token between Django and the local WIA scanner service."""
    env = os.environ.get("SCANNER_SERVICE_TOKEN", "").strip()
    if env:
        return env
    return _read_or_create(
        instance_dir(base_dir) / "scanner.token",
        lambda: secrets.token_urlsafe(48),
    )
