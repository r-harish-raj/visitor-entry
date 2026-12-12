"""Decode and validate identity-document images captured by the browser webcam.

The browser sends a canvas snapshot as a base64 ``data:`` URL. This module is
the trust boundary: it rejects anything that is not a supported still image,
enforces size/dimension limits, strips metadata by re-encoding to PNG, and
performs a cheap OpenCV readability check before the image reaches Tesseract.
"""
from __future__ import annotations

import base64
import binascii
import io
import json
import re
from dataclasses import dataclass, field

import cv2
import numpy as np
from django.conf import settings
from PIL import Image, ImageOps, UnidentifiedImageError

from . import preprocess

DATA_URL_RE = re.compile(
    r"^data:(image/(?:jpe?g|png|webp));base64,([A-Za-z0-9+/=\s]+)$",
    re.IGNORECASE | re.DOTALL,
)
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP"}
MULTIPART_TYPES = {"image/jpeg", "image/png", "image/webp", "image/jpg"}


class CaptureValidationError(RuntimeError):
    def __init__(self, message: str, code: str = "CAPTURE_FAILED", status: int = 400):
        super().__init__(message)
        self.code = code
        self.status = status


@dataclass
class CaptureImage:
    data: bytes
    width: int
    height: int
    source_label: str = "Webcam"
    warnings: list[str] = field(default_factory=list)
    quality: dict = field(default_factory=dict)


def _read_request(request) -> tuple[bytes, str, str]:
    """Return (raw bytes, declared mime type, camera label)."""
    content_type = (request.content_type or "").lower()
    if content_type.startswith("application/json"):
        try:
            body = json.loads(request.body.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CaptureValidationError(
                "The captured image request was not valid JSON.", "INVALID_REQUEST"
            ) from exc
        if not isinstance(body, dict):
            raise CaptureValidationError(
                "The captured image request was malformed.", "INVALID_REQUEST"
            )
        data_url = body.get("image")
        if not isinstance(data_url, str) or not data_url.strip():
            raise CaptureValidationError(
                "No captured image was received. Open the camera and capture the document.",
                "MISSING_IMAGE",
            )
        match = DATA_URL_RE.match(data_url.strip())
        if not match:
            raise CaptureValidationError(
                "The captured image is not a supported JPEG, PNG or WebP picture.",
                "UNSUPPORTED_IMAGE_TYPE",
                415,
            )
        mime = match.group(1).lower()
        encoded = re.sub(r"\s+", "", match.group(2))
        max_bytes = settings.CAMERA_MAX_IMAGE_BYTES
        # Reject before decoding when the base64 payload alone is already too big.
        if len(encoded) * 3 // 4 > max_bytes:
            raise CaptureValidationError(
                "The captured image is too large. Lower the camera resolution and try again.",
                "IMAGE_TOO_LARGE",
                413,
            )
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise CaptureValidationError(
                "The captured image data was corrupted. Capture the document again.",
                "INVALID_IMAGE_DATA",
            ) from exc
        label = str(body.get("source_label") or "Webcam")[:80]
        return raw, mime, label

    if content_type.startswith("multipart/form-data"):
        upload = request.FILES.get("image")
        if not upload:
            raise CaptureValidationError(
                "No captured image was received. Open the camera and capture the document.",
                "MISSING_IMAGE",
            )
        mime = (upload.content_type or "").lower()
        if mime not in MULTIPART_TYPES:
            raise CaptureValidationError(
                "The captured image is not a supported JPEG, PNG or WebP picture.",
                "UNSUPPORTED_IMAGE_TYPE",
                415,
            )
        max_bytes = settings.CAMERA_MAX_IMAGE_BYTES
        if upload.size > max_bytes:
            raise CaptureValidationError(
                "The captured image is too large. Lower the camera resolution and try again.",
                "IMAGE_TOO_LARGE",
                413,
            )
        label = str(request.POST.get("source_label") or "Webcam")[:80]
        return upload.read(max_bytes + 1), mime, label

    raise CaptureValidationError(
        "Send the captured image as JSON or multipart form data.",
        "UNSUPPORTED_REQUEST",
        415,
    )


def decode_capture(request) -> CaptureImage:
    raw, _mime, label = _read_request(request)
    max_bytes = settings.CAMERA_MAX_IMAGE_BYTES
    if not raw:
        raise CaptureValidationError("The captured image was empty.", "EMPTY_IMAGE")
    if len(raw) > max_bytes:
        raise CaptureValidationError(
            "The captured image is too large. Lower the camera resolution and try again.",
            "IMAGE_TOO_LARGE",
            413,
        )

    try:
        with Image.open(io.BytesIO(raw)) as probe:
            if (probe.format or "").upper() not in ALLOWED_FORMATS:
                raise CaptureValidationError(
                    "The captured image format is not supported.",
                    "UNSUPPORTED_IMAGE_TYPE",
                    415,
                )
            probe.verify()
        with Image.open(io.BytesIO(raw)) as source:
            source = ImageOps.exif_transpose(source)
            if getattr(source, "is_animated", False):
                source.seek(0)
            image = source.convert("RGB")
            width, height = image.size

            if width < settings.CAMERA_MIN_WIDTH or height < settings.CAMERA_MIN_HEIGHT:
                raise CaptureValidationError(
                    "The captured image is too small to read. Move closer to the document "
                    "or raise the camera resolution.",
                    "IMAGE_TOO_SMALL",
                    422,
                )
            if width * height > settings.CAMERA_MAX_PIXELS:
                raise CaptureValidationError(
                    "The captured image is too large to process. Lower the camera resolution.",
                    "IMAGE_TOO_LARGE",
                    413,
                )

            warnings, quality = _quality_report(image)

            buffer = io.BytesIO()
            image.save(buffer, format="PNG", optimize=True)
            png_bytes = buffer.getvalue()
    except CaptureValidationError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise CaptureValidationError(
            "The captured image could not be read. Capture the document again.",
            "INVALID_IMAGE_DATA",
        ) from exc

    if len(png_bytes) > max_bytes:
        raise CaptureValidationError(
            "The captured image is too large to process. Lower the camera resolution.",
            "IMAGE_TOO_LARGE",
            413,
        )

    return CaptureImage(
        data=png_bytes,
        width=width,
        height=height,
        source_label=label or "Webcam",
        warnings=warnings,
        quality=quality,
    )


def _document_region(rgb: np.ndarray) -> tuple[np.ndarray, bool]:
    """Return the detected card (or a central fallback) and a detection flag."""
    try:
        cropped = preprocess.crop_identity_document(rgb)
    except Exception:  # Detection must never reject an otherwise valid capture.
        cropped = rgb
    if cropped.size and cropped.shape[:2] != rgb.shape[:2]:
        return cropped, True
    height, width = rgb.shape[:2]
    top = int(height * 0.14)
    bottom = max(top + 1, int(height * 0.86))
    left = int(width * 0.14)
    right = max(left + 1, int(width * 0.86))
    return rgb[top:bottom, left:right], False


def _normalized_sharpness(gray: np.ndarray, width: int = 1000) -> float:
    """Laplacian variance at a fixed document width (scale-independent blur)."""
    if gray.size == 0:
        return 0.0
    if gray.shape[1] != width:
        scale = width / gray.shape[1]
        gray = cv2.resize(
            gray,
            (width, max(1, int(gray.shape[0] * scale))),
            interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR,
        )
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def _quality_report(image: Image.Image) -> tuple[list[str], dict]:
    """Measure the document region and reject only clearly unreadable frames."""
    rgb = np.asarray(image)
    whole_gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    brightness = float(whole_gray.mean())

    if brightness < 15:
        raise CaptureValidationError(
            "The captured image is too dark to read. Improve the lighting and capture again.",
            "CAPTURE_TOO_DARK",
            422,
        )
    if brightness > 248:
        raise CaptureValidationError(
            "The captured image is overexposed. Reduce glare or direct light and capture again.",
            "CAPTURE_TOO_BRIGHT",
            422,
        )

    region, detected = _document_region(rgb)
    gray = cv2.cvtColor(region, cv2.COLOR_RGB2GRAY)
    sharpness = _normalized_sharpness(gray)
    contrast = float(gray.std())
    brightness = float(gray.mean())
    glare = float(np.mean(gray >= 248))
    doc_width = int(region.shape[1])

    quality = {
        "brightness": round(brightness, 1),
        "contrast": round(contrast, 1),
        "sharpness": round(sharpness, 1),
        "glare": round(glare, 3),
        "document_detected": detected,
        "document_width": doc_width,
    }

    min_doc_width = int(getattr(settings, "CAMERA_MIN_DOC_WIDTH", 520))
    if detected and doc_width < min_doc_width:
        raise CaptureValidationError(
            "The document is too small in the frame. Move closer until it fills the guide "
            "and capture again.",
            "DOCUMENT_TOO_SMALL",
            422,
        )
    if contrast < float(getattr(settings, "CAMERA_MIN_CONTRAST", 10)):
        raise CaptureValidationError(
            "The captured document has too little contrast to read. Improve the lighting and "
            "avoid shadows, then capture again.",
            "CAPTURE_LOW_CONTRAST",
            422,
        )
    if sharpness < float(getattr(settings, "CAMERA_BLUR_REJECT", 15)):
        raise CaptureValidationError(
            "The captured document is too blurry to read. Hold it flat and steady, let the "
            "camera focus, then capture again.",
            "DOCUMENT_TOO_BLURRY",
            422,
        )

    warnings: list[str] = []
    if sharpness < float(getattr(settings, "CAMERA_BLUR_WARN", 45)):
        warnings.append(
            "The capture looks slightly soft. Hold the document steady and wait for the camera "
            "to focus if fields were not read."
        )
    if detected and doc_width < int(getattr(settings, "CAMERA_DOC_WIDTH_WARN", 900)):
        warnings.append(
            "The document is small in the frame. Move closer so it fills the guide for better "
            "OCR accuracy."
        )
    if brightness < 55:
        warnings.append("The capture is quite dark. Improve the lighting if details were not read.")
    if contrast < float(getattr(settings, "CAMERA_CONTRAST_WARN", 18)):
        warnings.append(
            "The capture has low contrast. Avoid shadows and direct light if details were not read."
        )
    if glare > float(getattr(settings, "CAMERA_GLARE_WARN", 0.08)):
        warnings.append(
            "Bright reflections were detected. Tilt the document or move the light source if "
            "details were not read."
        )
    return warnings, quality
