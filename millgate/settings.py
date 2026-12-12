"""
Django settings for the Mill Gate Visitor Management System.

This is a single-workstation deployment: Django runs on the gate computer. The
gate operator captures identity documents with the browser webcam; the still
image is posted to Django and processed locally with OpenCV and Tesseract OCR.
No identity image is written to the database unless retention is explicitly
enabled.
"""
from __future__ import annotations

import os
from pathlib import Path

from core.env import load_env_file
from core.secrets import (
    get_field_encryption_key,
    get_scanner_token,
    get_secret_key,
    instance_dir,
)

BASE_DIR = Path(__file__).resolve().parent.parent
load_env_file(BASE_DIR / ".env")

INSTANCE_DIR = instance_dir(BASE_DIR)


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def env_list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


DEBUG = env_bool("DEBUG", False)
SECRET_KEY = get_secret_key(BASE_DIR)
FIELD_ENCRYPTION_KEY = get_field_encryption_key(BASE_DIR)

ALLOWED_HOSTS = env_list("ALLOWED_HOSTS", "127.0.0.1,localhost,testserver")
CSRF_TRUSTED_ORIGINS = env_list(
    "CSRF_TRUSTED_ORIGINS", "http://127.0.0.1:8000,http://localhost:8000"
)

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "core",
    "visitors",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "millgate.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "visitors.context_processors.gate_context",
            ],
        },
    },
]

WSGI_APPLICATION = "millgate.wsgi.application"
ASGI_APPLICATION = "millgate.asgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
        "OPTIONS": {"timeout": 30},
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-in"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
MEDIA_ROOT = BASE_DIR / "media"
MEDIA_URL = ""  # Scanned documents are never served from a public media URL.

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "login"

SESSION_COOKIE_NAME = "millgate_session"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = 12 * 60 * 60
SESSION_SAVE_EVERY_REQUEST = True
CSRF_COOKIE_NAME = "millgate_csrf"
CSRF_COOKIE_HTTPONLY = False
CSRF_COOKIE_SAMESITE = "Lax"

SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"

# --- Browser webcam document capture ---------------------------------------
# The browser captures the identity document and posts a still image to Django.
# These limits are enforced again on the server; the browser values are only UI.
CAMERA_MAX_IMAGE_BYTES = int(
    os.environ.get("CAMERA_MAX_IMAGE_BYTES", str(12 * 1024 * 1024))
)
CAMERA_MIN_WIDTH = int(os.environ.get("CAMERA_MIN_WIDTH", "480"))
CAMERA_MIN_HEIGHT = int(os.environ.get("CAMERA_MIN_HEIGHT", "360"))
CAMERA_MAX_PIXELS = int(os.environ.get("CAMERA_MAX_PIXELS", str(40_000_000)))

# Quality gates measure the document itself, never the background. Sharpness is
# a Laplacian variance at a fixed 480 px document width with sensor noise and
# paper brightness factored out. Limits were calibrated on synthetic ID cards
# (20-50 cm, 0-8 px defocus, full and half light) against real Tesseract results:
# below 12 no readable card was seen, and cards under 200 px wide failed even
# when perfectly sharp. The small name and date on a real Aadhaar need about
# 400 px; the larger ID number is readable from about 260 px. The live preview is graded with the same limits.
CAMERA_MIN_DOC_WIDTH = int(os.environ.get("CAMERA_MIN_DOC_WIDTH", "200"))
CAMERA_DOC_WIDTH_WARN = int(os.environ.get("CAMERA_DOC_WIDTH_WARN", "400"))
CAMERA_BLUR_REJECT = float(os.environ.get("CAMERA_BLUR_REJECT", "12"))
CAMERA_BLUR_WARN = float(os.environ.get("CAMERA_BLUR_WARN", "28"))
CAMERA_MIN_WHITE = float(os.environ.get("CAMERA_MIN_WHITE", "55"))
CAMERA_WHITE_WARN = float(os.environ.get("CAMERA_WHITE_WARN", "90"))
CAMERA_MIN_CONTRAST = float(os.environ.get("CAMERA_MIN_CONTRAST", "8"))
CAMERA_CONTRAST_WARN = float(os.environ.get("CAMERA_CONTRAST_WARN", "14"))
CAMERA_GLARE_WARN = float(os.environ.get("CAMERA_GLARE_WARN", "0.25"))

# A canvas JPEG snapshot is base64 encoded inside JSON, so allow a little more
# than the raw image limit before Django rejects the request body.
DATA_UPLOAD_MAX_MEMORY_SIZE = int(
    os.environ.get("DATA_UPLOAD_MAX_MEMORY_SIZE", str(20 * 1024 * 1024))
)

# --- Legacy local physical scanner bridge (not used by the webcam workflow) --
# Kept for reference/deployments that still run the WIA bridge. The webcam
# capture path never calls it.
SCANNER_SERVICE_URL = os.environ.get("SCANNER_SERVICE_URL", "http://127.0.0.1:8765").rstrip("/")
SCANNER_SERVICE_TOKEN = get_scanner_token(BASE_DIR)
SCANNER_STATUS_TIMEOUT = float(os.environ.get("SCANNER_STATUS_TIMEOUT", "4"))
SCANNER_DETECTION_TIMEOUT = float(os.environ.get("SCANNER_DETECTION_TIMEOUT", "28"))
SCANNER_START_TIMEOUT = float(os.environ.get("SCANNER_START_TIMEOUT", "15"))
SCANNER_SCAN_TIMEOUT = int(os.environ.get("SCANNER_SCAN_TIMEOUT", "180"))
SCANNER_MAX_IMAGE_BYTES = int(os.environ.get("SCANNER_MAX_IMAGE_BYTES", str(25 * 1024 * 1024)))

# --- OCR --------------------------------------------------------------------
TESSERACT_CMD = os.environ.get("TESSERACT_CMD", "").strip()
OCR_LANGUAGES = os.environ.get("OCR_LANGUAGES", "eng").strip() or "eng"
OCR_TIMEOUT_SECONDS = int(os.environ.get("OCR_TIMEOUT_SECONDS", "60"))
OCR_MIN_CONFIDENCE = float(os.environ.get("OCR_MIN_CONFIDENCE", "45"))

# Keeping ID images is optional and off by default. When enabled, files are
# stored under MEDIA_ROOT and are only reachable through an authenticated,
# staff-only Django view.
SCAN_IMAGE_RETENTION = env_bool("SCAN_IMAGE_RETENTION", False)
SCAN_JOB_TTL_SECONDS = int(os.environ.get("SCAN_JOB_TTL_SECONDS", "1800"))
SCAN_WORK_DIR = INSTANCE_DIR / "scan_work"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "standard": {"format": "%(asctime)s %(levelname)s %(name)s %(message)s"},
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "standard"},
        "file": {
            "class": "logging.handlers.RotatingFileHandler",
            "filename": INSTANCE_DIR / "millgate.log",
            "maxBytes": 2_000_000,
            "backupCount": 4,
            "formatter": "standard",
            "encoding": "utf-8",
        },
    },
    "root": {"handlers": ["console", "file"], "level": "INFO"},
    "loggers": {
        "django.request": {"handlers": ["console", "file"], "level": "WARNING", "propagate": False},
        "visitors": {"handlers": ["console", "file"], "level": "INFO", "propagate": False},
    },
}
