"""OpenCV image enhancement for scanned identity documents."""
from __future__ import annotations

import math

import cv2
import numpy as np
from PIL import Image, ImageOps

Image.MAX_IMAGE_PIXELS = 60_000_000


class ImageProcessingError(RuntimeError):
    pass


def load_image(image_path: str) -> np.ndarray:
    try:
        with Image.open(image_path) as pil_image:
            pil_image = ImageOps.exif_transpose(pil_image).convert("RGB")
            image = np.array(pil_image)
    except Exception as exc:  # Pillow raises several format-specific errors.
        raise ImageProcessingError(f"Scanned image could not be opened: {exc}") from exc
    if image.size == 0:
        raise ImageProcessingError("Scanned image is empty.")
    if image.shape[0] < 80 or image.shape[1] < 80:
        raise ImageProcessingError("Scanned image is too small to read.")
    return image


def _order_points(points: np.ndarray) -> np.ndarray:
    # cv2.approxPolyDP returns (4, 1, 2); flatten to (4, 2) before ordering.
    points = np.asarray(points, dtype="float32").reshape(-1, 2)
    if len(points) != 4:
        raise ImageProcessingError("Document corner detection requires exactly four points.")
    rect = np.zeros((4, 2), dtype="float32")
    sums = points.sum(axis=1)
    rect[0] = points[np.argmin(sums)]
    rect[2] = points[np.argmax(sums)]
    diffs = np.diff(points, axis=1)
    rect[1] = points[np.argmin(diffs)]
    rect[3] = points[np.argmax(diffs)]
    return rect


def _warp(points: np.ndarray, image: np.ndarray) -> np.ndarray:
    rect = _order_points(np.asarray(points).astype("float32"))
    top_left, top_right, bottom_right, bottom_left = rect
    width_a = np.linalg.norm(bottom_right - bottom_left)
    width_b = np.linalg.norm(top_right - top_left)
    height_a = np.linalg.norm(top_right - bottom_right)
    height_b = np.linalg.norm(top_left - bottom_left)
    width = int(max(width_a, width_b))
    height = int(max(height_a, height_b))
    if width < 200 or height < 120:
        return image
    destination = np.array(
        [[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]],
        dtype="float32",
    )
    matrix = cv2.getPerspectiveTransform(rect, destination)
    return cv2.warpPerspective(image, matrix, (width, height), flags=cv2.INTER_CUBIC)


def crop_identity_document(image: np.ndarray) -> np.ndarray:
    """Best-effort perspective crop of a card in a capture or scan."""
    height, width = image.shape[:2]
    if height == 0 or width == 0:
        return image
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    blurred = cv2.GaussianBlur(gray, (5, 5), 0)
    edges = cv2.Canny(blurred, 50, 150)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    edges = cv2.dilate(edges, kernel, iterations=2)
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    best = None
    best_area = 0.0
    total_area = float(height * width)
    for contour in contours:
        area = cv2.contourArea(contour)
        fraction = area / total_area
        if not 0.012 <= fraction <= 0.85:
            continue
        perimeter = cv2.arcLength(contour, True)
        approx = cv2.approxPolyDP(contour, 0.02 * perimeter, True)
        if len(approx) != 4 or not cv2.isContourConvex(approx):
            continue
        (_, _), (rect_width, rect_height), _ = cv2.minAreaRect(contour)
        if rect_width < 1 or rect_height < 1:
            continue
        aspect = max(rect_width, rect_height) / min(rect_width, rect_height)
        if not 1.25 <= aspect <= 2.05:
            continue
        if area > best_area:
            best = approx
            best_area = area
    if best is None:
        return image
    cropped = _warp(best, image)
    if cropped.shape[0] > cropped.shape[1]:
        cropped = cv2.rotate(cropped, cv2.ROTATE_90_CLOCKWISE)
    return cropped


def resize_for_ocr(image: np.ndarray) -> np.ndarray:
    height, width = image.shape[:2]
    longest = max(height, width)
    shortest = min(height, width)
    scale = 1.0
    if longest < 1400:
        scale = min(2.0, 2200 / max(1, longest))
    elif shortest < 900:
        scale = min(1.8, 1500 / max(1, shortest))
    elif longest > 3200:
        scale = 3200 / longest
    if abs(scale - 1.0) > 0.05:
        interpolation = cv2.INTER_CUBIC if scale > 1 else cv2.INTER_AREA
        image = cv2.resize(
            image,
            (max(1, int(width * scale)), max(1, int(height * scale))),
            interpolation=interpolation,
        )
    return image


def deskew(gray: np.ndarray) -> np.ndarray:
    edges = cv2.Canny(gray, 50, 150, apertureSize=3)
    lines = cv2.HoughLinesP(
        edges,
        1,
        np.pi / 180,
        threshold=100,
        minLineLength=max(80, gray.shape[1] // 6),
        maxLineGap=20,
    )
    if lines is None:
        return gray
    angles: list[float] = []
    for line in np.asarray(lines).reshape(-1, 4):
        x1, y1, x2, y2 = line
        if x2 == x1:
            continue
        angle = math.degrees(math.atan2(y2 - y1, x2 - x1))
        if abs(angle) <= 20:
            angles.append(angle)
    if len(angles) < 8:
        return gray
    median_angle = float(np.median(angles))
    if abs(median_angle) < 0.25 or abs(median_angle) > 15:
        return gray
    height, width = gray.shape[:2]
    center = (width / 2, height / 2)
    matrix = cv2.getRotationMatrix2D(center, median_angle, 1.0)
    return cv2.warpAffine(
        gray,
        matrix,
        (width, height),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=255,
    )


def enhance(image: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    gray = deskew(gray)
    clahe = cv2.createCLAHE(clipLimit=2.4, tileGridSize=(8, 8))
    gray = clahe.apply(gray)
    gray = cv2.bilateralFilter(gray, 5, 45, 45)
    blurred = cv2.GaussianBlur(gray, (0, 0), 2.0)
    sharpened = cv2.addWeighted(gray, 1.45, blurred, -0.45, 0)
    binary = cv2.adaptiveThreshold(
        sharpened,
        255,
        cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
        cv2.THRESH_BINARY,
        31,
        15,
    )
    binary = cv2.medianBlur(binary, 3)
    return sharpened, binary


def prepare_variants(image_path: str, rotation: int = 0) -> dict[str, np.ndarray]:
    image = load_image(image_path)
    image = crop_identity_document(image)
    if rotation:
        if rotation == 90:
            image = cv2.rotate(image, cv2.ROTATE_90_CLOCKWISE)
        elif rotation == 180:
            image = cv2.rotate(image, cv2.ROTATE_180)
        elif rotation == 270:
            image = cv2.rotate(image, cv2.ROTATE_90_COUNTERCLOCKWISE)
    image = resize_for_ocr(image)
    enhanced, binary = enhance(image)
    return {"enhanced": enhanced, "binary": binary}
