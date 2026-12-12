"""Configuration shared by the local WIA scanner bridge."""
from __future__ import annotations

import os
import secrets
from pathlib import Path

SERVICE_DIR = Path(__file__).resolve().parent
PROJECT_DIR = SERVICE_DIR.parent


def _instance_dir() -> Path:
    configured = os.environ.get("MILLGATE_INSTANCE_DIR")
    path = Path(configured) if configured else PROJECT_DIR / "instance"
    path.mkdir(parents=True, exist_ok=True)
    return path


INSTANCE_DIR = _instance_dir()
TOKEN_FILE = INSTANCE_DIR / "scanner.token"
LOG_FILE = INSTANCE_DIR / "scanner_service.log"
WORK_DIR = INSTANCE_DIR / "scanner_jobs"
HOST = os.environ.get("SCANNER_SERVICE_HOST", "127.0.0.1")
PORT = int(os.environ.get("SCANNER_SERVICE_PORT", "8765"))
TOKEN = os.environ.get("SCANNER_SERVICE_TOKEN", "").strip() or (
    TOKEN_FILE.read_text(encoding="utf-8").strip() if TOKEN_FILE.exists() else ""
)
if not TOKEN:
    TOKEN = secrets.token_urlsafe(48)
    TOKEN_FILE.write_text(TOKEN, encoding="utf-8")
    try:
        TOKEN_FILE.chmod(0o600)
    except OSError:
        pass

SCAN_TIMEOUT_SECONDS = int(os.environ.get("SCANNER_SCAN_TIMEOUT", "180"))
DEVICE_TIMEOUT_SECONDS = int(os.environ.get("SCANNER_DEVICE_TIMEOUT", "12"))
MAX_IMAGE_BYTES = int(os.environ.get("SCANNER_MAX_IMAGE_BYTES", str(25 * 1024 * 1024)))
JOB_TTL_SECONDS = int(os.environ.get("SCANNER_JOB_TTL", "600"))
