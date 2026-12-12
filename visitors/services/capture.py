"""Decode and validate identity-document images captured by the browser webcam.

The browser sends a canvas snapshot as a base64 ``data:`` URL. This module is
the trust boundary: it rejects anything that is not a supported still image,
enforces size/dimension limits, strips metadata by re-encoding to PNG, and
checks with OpenCV that the document itself is readable before the image
reaches Tesseract. The live preview is graded by the same rules.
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
    def __init__(
        self,
        message: str,
        code: str = "CAPTURE_FAILED",
        status: int = 400,
        quality: dict | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.status = status
        self.quality = quality or {}


@dataclass
class CaptureImage:
    data: bytes
    width: int
    height: int
    source_label: str = "Webcam"
    warnings: list[str] = field(default_factory=list)
    quality: dict = field(default_factory=dict)
    # Corners of the document in image pixels; None means the whole frame.
    document_quad: np.ndarray | None = None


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


def _read_guide(request) -> tuple[float, float, float, float] | None:
    """Return the on-screen alignment guide as frame fractions, if supplied.

    It only tells the detector where the operator aligned the document. A
    missing or malformed guide is ignored rather than rejected.
    """
    if not (request.content_type or "").lower().startswith("application/json"):
        return None
    guide = json.loads(request.body.decode("utf-8") or "{}").get("guide")
    if not isinstance(guide, dict):
        return None
    try:
        x, y, width, height = (float(guide[key]) for key in ("x", "y", "width", "height"))
    except (KeyError, TypeError, ValueError):
        return None
    inside = 0 <= x < 1 and 0 <= y < 1 and x + width <= 1.001 and y + height <= 1.001
    if not inside or width < 0.05 or height < 0.05:
        return None
    return x, y, width, height


def _open_capture(request) -> tuple[Image.Image, str]:
    """Validate the upload and return the decoded RGB frame and camera label."""
    raw, _mime, label = _read_request(request)
    if not raw:
        raise CaptureValidationError("The captured image was empty.", "EMPTY_IMAGE")
    if len(raw) > settings.CAMERA_MAX_IMAGE_BYTES:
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
            width, height = probe.size
            if width * height > settings.CAMERA_MAX_PIXELS:
                raise CaptureValidationError(
                    "The captured image is too large to process. Lower the camera resolution.",
                    "IMAGE_TOO_LARGE",
                    413,
                )
            probe.verify()
        with Image.open(io.BytesIO(raw)) as source:
            source = ImageOps.exif_transpose(source)
            if getattr(source, "is_animated", False):
                source.seek(0)
            image = source.convert("RGB")
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise CaptureValidationError(
            "The captured image could not be read. Capture the document again.",
            "INVALID_IMAGE_DATA",
        ) from exc

    if image.width < settings.CAMERA_MIN_WIDTH or image.height < settings.CAMERA_MIN_HEIGHT:
        raise CaptureValidationError(
            "The captured image is too small to read. Raise the camera resolution.",
            "IMAGE_TOO_SMALL",
            422,
        )
    return image, label or "Webcam"


def decode_capture(request) -> CaptureImage:
    image, label = _open_capture(request)
    warnings, quality, quad = _quality_report(image, _read_guide(request))

    buffer = io.BytesIO()
    image.save(buffer, format="PNG", compress_level=3)
    png_bytes = buffer.getvalue()
    # PNG is lossless, so it is far larger than the JPEG the limit applies to.
    if len(png_bytes) > settings.CAMERA_MAX_IMAGE_BYTES * 4:
        raise CaptureValidationError(
            "The captured image is too large to process. Lower the camera resolution.",
            "IMAGE_TOO_LARGE",
            413,
        )
    return CaptureImage(
        data=png_bytes,
        width=image.width,
        height=image.height,
        source_label=label,
        warnings=warnings,
        quality=quality,
        document_quad=quad,
    )


_LIVE_STATUS = {
    "DOCUMENT_TOO_BLURRY": "BLURRY",
    "DOCUMENT_TOO_SMALL": "TOO_SMALL",
    "DOCUMENT_NOT_DETECTED": "NOT_DETECTED",
    "CAPTURE_TOO_DARK": "LIGHTING",
    "CAPTURE_TOO_BRIGHT": "LIGHTING",
    "CAPTURE_LOW_CONTRAST": "LIGHTING",
}


def check_frame(request) -> dict:
    """Grade a preview frame with the same rules as a capture; store nothing."""
    image, _label = _open_capture(request)
    # Card width below which fine print is doubtful, for distance advice only.
    fine_print_width = settings.CAMERA_DOC_WIDTH_WARN
    try:
        _warnings, quality, _quad = _quality_report(image, _read_guide(request))
    except CaptureValidationError as exc:
        return {
            "status": _LIVE_STATUS.get(exc.code, "BLURRY"),
            "code": exc.code,
            "message": str(exc),
            "quality": exc.quality,
            "fine_print_width": fine_print_width,
        }
    soft = quality["sharpness"] < settings.CAMERA_BLUR_WARN
    return {
        "status": "SOFT" if soft else "READY",
        "code": "",
        "message": "",
        "quality": quality,
        "fine_print_width": fine_print_width,
    }


def _guide_quad(shape, guide, margin: float = 0.0) -> np.ndarray:
    height, width = shape[:2]
    x, y, w, h = guide
    left, right = max(0.0, x - w * margin) * width, min(1.0, x + w * (1 + margin)) * width
    top, bottom = max(0.0, y - h * margin) * height, min(1.0, y + h * (1 + margin)) * height
    return np.array(
        [[left, top], [right, top], [right, bottom], [left, bottom]], dtype=np.float32
    )


def _locate_document(rgb: np.ndarray, guide) -> tuple[np.ndarray | None, bool]:
    """Return (document corners, whether a card edge was really found)."""
    quad = preprocess.find_document_quad(rgb)
    if quad is not None:
        return quad, True
    if not guide:
        return None, False
    # Cropping to the guide removes background clutter and magnifies the card.
    area = np.rint(_guide_quad(rgb.shape, guide, margin=0.18)).astype(int)
    (left, top), (right, bottom) = area[0], area[2]
    quad = preprocess.find_document_quad(rgb[top:bottom, left:right])
    if quad is not None:
        return quad + np.float32([left, top]), True
    return _guide_quad(rgb.shape, guide, margin=0.03), False


def _inner_gray(rgb: np.ndarray, quad: np.ndarray | None) -> np.ndarray:
    """Document pixels only, inset so the card border cannot look like focus."""
    if quad is None:
        region, inset_x, inset_y = rgb, 0.14, 0.14
    else:
        region, inset_x, inset_y = preprocess._warp(quad, rgb), 0.04, 0.06
    gray = cv2.cvtColor(region, cv2.COLOR_RGB2GRAY)
    height, width = gray.shape
    top, left = int(height * inset_y), int(width * inset_x)
    return gray[top:height - top, left:width - left]


SHARPNESS_WIDTH = 480


def measure_sharpness(gray: np.ndarray) -> float:
    """Laplacian variance of the document at a fixed width.

    Two corrections make one threshold usable across webcams: sensor noise is
    subtracted (a dark, grainy, defocused frame must not look sharp), and the
    result is scaled to a common paper brightness.
    """
    if gray.size == 0 or gray.shape[1] < 8 or gray.shape[0] < 8:
        return 0.0
    scale = SHARPNESS_WIDTH / gray.shape[1]
    resized = cv2.resize(
        gray,
        (SHARPNESS_WIDTH, max(8, round(gray.shape[0] * scale))),
        interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC,
    ).astype(np.float32)
    smooth = cv2.GaussianBlur(resized, (0, 0), 0.8)
    laplacian = cv2.Laplacian(smooth, cv2.CV_32F)
    # The quietest fifth of the page is blank paper even on dense documents.
    noise = float(np.percentile(np.abs(laplacian), 20)) / 0.2533
    white = max(25.0, float(np.percentile(smooth, 90)))
    return max(0.0, float(laplacian.var()) - noise ** 2) * (200.0 / white) ** 2


def count_text_lines(gray: np.ndarray) -> int:
    """Count printed-line shapes: wide, short runs of dark strokes."""
    if gray.size == 0 or gray.shape[1] < 8:
        return 0
    width = 640
    height = max(8, round(gray.shape[0] * width / gray.shape[1]))
    resized = cv2.resize(gray, (width, height), interpolation=cv2.INTER_AREA)
    strokes = cv2.morphologyEx(resized, cv2.MORPH_BLACKHAT, np.ones((13, 13), np.uint8))
    darkest = float(np.percentile(strokes, 98))
    # Scuffs on a wall measured 0.08 of paper brightness on a real webcam; print
    # stayed above 0.15 even when badly blurred.
    if darkest < 0.11 * float(np.percentile(gray, 90)):
        return 0
    level = max(12.0, darkest * 0.45)
    mask = (strokes > level).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((1, 17), np.uint8))
    count, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    found = 0
    for index in range(1, count):
        _, _, box_w, box_h, area = stats[index]
        if 5 <= box_h <= 60 and box_w >= 2.5 * box_h and box_w >= 30 and area > 0.3 * box_w * box_h:
            found += 1
    return found


def _quality_report(image: Image.Image, guide=None) -> tuple[list[str], dict, np.ndarray | None]:
    """Measure the document itself and reject frames OCR could not read."""
    rgb = np.asarray(image)
    frame_brightness = float(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).mean())
    if frame_brightness > 253:
        raise CaptureValidationError(
            "The captured image is overexposed. Reduce glare or direct light and capture again.",
            "CAPTURE_TOO_BRIGHT",
            422,
        )

    quad, detected = _locate_document(rgb, guide)
    gray = _inner_gray(rgb, quad)
    white = float(np.percentile(gray, 90))
    contrast = float(gray.std())
    sharpness = measure_sharpness(gray)
    glare = float(np.mean(gray >= 252))
    text_lines = count_text_lines(gray)
    if quad is None:
        doc_width = int(gray.shape[1])
    else:
        sides = [float(np.hypot(*(quad[(i + 1) % 4] - quad[i]))) for i in range(4)]
        doc_width = int(max(sides))

    quality = {
        "brightness": round(float(gray.mean()), 1),
        "white_level": round(white, 1),
        "contrast": round(contrast, 1),
        "sharpness": round(sharpness, 1),
        "glare": round(glare, 3),
        "text_lines": text_lines,
        "document_detected": detected,
        "document_width": doc_width,
        "image_width": int(rgb.shape[1]),
        "image_height": int(rgb.shape[0]),
    }

    def reject(message: str, code: str):
        raise CaptureValidationError(message, code, 422, quality)

    if white < settings.CAMERA_MIN_WHITE:
        reject(
            "The captured document is too dark to read. Improve the lighting and capture again.",
            "CAPTURE_TOO_DARK",
        )
    if not detected and contrast < settings.CAMERA_MIN_CONTRAST:
        reject(
            "No identity document was found in the guide. Place the document inside the "
            "guide and capture again.",
            "DOCUMENT_NOT_DETECTED",
        )
    if contrast < settings.CAMERA_MIN_CONTRAST:
        reject(
            "The captured document has too little contrast to read. Improve the lighting and "
            "avoid shadows, then capture again.",
            "CAPTURE_LOW_CONTRAST",
        )
    if not detected and text_lines < 2:
        reject(
            "No identity document was found in the guide. Place the whole document inside the "
            "guide, text side up, and capture again.",
            "DOCUMENT_NOT_DETECTED",
        )
    # Checked before focus: a distant card also scores as soft, but the remedy differs.
    if detected and doc_width < settings.CAMERA_MIN_DOC_WIDTH:
        reject(
            "The document is too small in the frame. Move it slowly closer until it fills the "
            "guide, and stop before the text turns soft.",
            "DOCUMENT_TOO_SMALL",
        )
    if sharpness < settings.CAMERA_BLUR_REJECT:
        reject(
            "The document is out of focus, so its text cannot be read. If the background looks "
            "sharper than the card, move the card farther from the camera. Hold it still, wait "
            "for Document Ready, and retake the photo.",
            "DOCUMENT_TOO_BLURRY",
        )

    warnings: list[str] = []
    if sharpness < settings.CAMERA_BLUR_WARN:
        warnings.append(
            "The photo is slightly soft. If fields are missing or wrong, adjust the distance "
            "and retake it."
        )
    if detected and doc_width < settings.CAMERA_DOC_WIDTH_WARN:
        warnings.append(
            "The document is small in the photo, so fine print such as the name or date of birth "
            "may be missing. Check every field against the card."
        )
    if white < settings.CAMERA_WHITE_WARN:
        warnings.append("The photo is quite dark. Improve the lighting if details were not read.")
    if contrast < settings.CAMERA_CONTRAST_WARN:
        warnings.append(
            "The photo has low contrast. Avoid shadows and direct light if details were not read."
        )
    if glare > settings.CAMERA_GLARE_WARN:
        warnings.append(
            "Bright reflections were detected. Tilt the document or move the light source if "
            "details were not read."
        )
    return warnings, quality, quad
