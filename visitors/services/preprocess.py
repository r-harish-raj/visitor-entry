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


# ID-1 cards (Aadhaar, PAN, voter, licence) are 85.6 x 54 mm.
CARD_ASPECT = 85.6 / 54.0
# Document width used for OCR. Wider upscaling added no accuracy on 720p frames.
OCR_CARD_WIDTH = 1200


def _warp(points: np.ndarray, image: np.ndarray, width: int | None = None,
          pad: float = 0.0) -> np.ndarray:
    """Perspective-correct a quadrilateral in a single resampling step."""
    rect = _order_points(np.asarray(points).astype("float32"))
    top_left, top_right, bottom_right, bottom_left = rect
    side_w = max(
        np.linalg.norm(bottom_right - bottom_left), np.linalg.norm(top_right - top_left)
    )
    side_h = max(
        np.linalg.norm(top_right - bottom_right), np.linalg.norm(top_left - bottom_left)
    )
    if side_w < 40 or side_h < 40:
        return image
    out_w = int(width or round(side_w))
    out_h = max(1, int(round(out_w * side_h / side_w)))
    dx, dy = out_w * pad, out_h * pad
    destination = np.array(
        [[dx, dy], [out_w - 1 - dx, dy], [out_w - 1 - dx, out_h - 1 - dy], [dx, out_h - 1 - dy]],
        dtype="float32",
    )
    matrix = cv2.getPerspectiveTransform(rect, destination)
    return cv2.warpPerspective(
        image, matrix, (out_w, out_h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE
    )


def _edges_of(quad: np.ndarray) -> list[np.ndarray]:
    return [quad[(index + 1) % 4] - quad[index] for index in range(4)]


def _is_card_shape(quad: np.ndarray) -> bool:
    """Accept only near-rectangles with a card-like aspect ratio."""
    edges = _edges_of(quad)
    lengths = [float(np.hypot(*edge)) for edge in edges]
    if min(lengths) < 8:
        return False
    if max(lengths[0], lengths[2]) / min(lengths[0], lengths[2]) > 1.22:
        return False
    if max(lengths[1], lengths[3]) / min(lengths[1], lengths[3]) > 1.22:
        return False
    for index in range(4):
        following = (index + 1) % 4
        cosine = abs(float(np.dot(edges[index], edges[following])))
        if cosine / (lengths[index] * lengths[following]) > 0.23:
            return False
    return 1.25 <= _aspect(quad) <= 2.05


def _aspect(quad: np.ndarray) -> float:
    lengths = [float(np.hypot(*edge)) for edge in _edges_of(quad)]
    first, second = (lengths[0] + lengths[2]) / 2, (lengths[1] + lengths[3]) / 2
    return max(first, second) / max(1e-6, min(first, second))


def _normal_profile(grad_x, grad_y, start, end, offsets, samples=48):
    """Gradient across a side, sampled at the given offsets from it."""
    height, width = grad_x.shape
    vector = end - start
    length = float(np.hypot(*vector))
    normal = np.array([-vector[1], vector[0]]) / max(length, 1e-6)
    steps = np.linspace(0.08, 0.92, samples)[:, None]
    points = (start + vector * steps)[:, None, :] + normal * offsets[None, :, None]
    x = np.clip(np.rint(points[..., 0]).astype(int), 0, width - 1)
    y = np.clip(np.rint(points[..., 1]).astype(int), 0, height - 1)
    return points, np.abs(grad_x[y, x] * normal[0] + grad_y[y, x] * normal[1])


def _snap_to_edges(grad_x, grad_y, quad: np.ndarray) -> np.ndarray | None:
    """Fit a line to the real edge along each side and re-intersect the corners.

    Contours often swallow neighbouring clutter; without this step a wrong
    corner would skew the perspective correction and make sharp text unreadable.
    """
    size = max(np.hypot(*edge) for edge in _edges_of(quad))
    for reach in (max(4.0, size * 0.04), max(3.0, size * 0.015)):
        offsets = np.arange(-reach, reach + 0.1, 0.5)
        lines = []
        for index in range(4):
            points, gradient = _normal_profile(
                grad_x, grad_y, quad[index], quad[(index + 1) % 4], offsets
            )
            rows = np.arange(len(points))
            peak = gradient.argmax(axis=1)
            valid = gradient[rows, peak] > 8
            if valid.sum() < 16:
                return None
            selected = points[rows, peak][valid].astype(np.float32)
            vx, vy, x0, y0 = cv2.fitLine(selected, cv2.DIST_HUBER, 0, 0.01, 0.01).ravel()
            lines.append((np.array([x0, y0]), np.array([vx, vy])))
        corners = []
        for index in range(4):
            (p1, d1), (p2, d2) = lines[index - 1], lines[index]
            determinant = d2[0] * d1[1] - d1[0] * d2[1]
            if abs(determinant) < 0.3:
                return None
            delta = p2 - p1
            corners.append(p1 + d1 * (d2[0] * delta[1] - delta[0] * d2[1]) / determinant)
        quad = np.asarray(corners, dtype=np.float32)
    return quad


def _edge_support(grad_x, grad_y, quad: np.ndarray) -> float:
    """Share of each side that lies on a visible edge, biased to the weakest."""
    offsets = np.array([-1.0, 0.0, 1.0])
    shares = []
    for index in range(4):
        _, gradient = _normal_profile(
            grad_x, grad_y, quad[index], quad[(index + 1) % 4], offsets, samples=40
        )
        shares.append(float(np.mean(gradient.max(axis=1) > 14)))
    return min(shares) * 0.6 + float(np.mean(shares)) * 0.4


def _find_quad_at(image: np.ndarray, size: int) -> np.ndarray | None:
    full_h, full_w = image.shape[:2]
    scale = min(1.0, size / max(full_h, full_w))
    small = (
        cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        if scale < 1 else image
    )
    height, width = small.shape[:2]
    lab = cv2.cvtColor(small, cv2.COLOR_RGB2LAB)
    channels = [cv2.GaussianBlur(lab[..., index], (5, 5), 0) for index in range(3)]
    grad_x = grad_y = None
    for index, channel in enumerate(channels):
        # Colour edges matter for a white card on a light desk.
        gain = 4.0 if index == 0 else 2.0
        gx = cv2.Sobel(channel, cv2.CV_32F, 1, 0) / gain
        gy = cv2.Sobel(channel, cv2.CV_32F, 0, 1) / gain
        if grad_x is None:
            grad_x, grad_y = gx, gy
        else:
            stronger = np.hypot(gx, gy) > np.hypot(grad_x, grad_y)
            grad_x, grad_y = np.where(stronger, gx, grad_x), np.where(stronger, gy, grad_y)

    kernel3, kernel5 = np.ones((3, 3), np.uint8), np.ones((5, 5), np.uint8)
    masks = []
    for index, channel in enumerate(channels):
        for low, high in (((15, 45), (40, 110)) if index == 0 else ((10, 30),)):
            edges = cv2.Canny(channel, low, high)
            masks.append(cv2.dilate(edges, kernel3))
            masks.append(cv2.morphologyEx(edges, cv2.MORPH_CLOSE, kernel5, iterations=2))
    otsu = cv2.threshold(channels[0], 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[0]
    for level in sorted({int(np.clip(otsu + step, 20, 235)) for step in (-25, 0, 25, 45)}):
        bright = (channels[0] > level).astype(np.uint8) * 255
        masks.append(cv2.morphologyEx(bright, cv2.MORPH_OPEN, kernel5))

    best, best_score, seen = None, 0.0, set()
    for mask in masks:
        contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            _, (box_w, box_h), _ = cv2.minAreaRect(contour)
            if min(box_w, box_h) < height * 0.10 or box_w * box_h < height * width * 0.015:
                continue
            hull = cv2.convexHull(contour)
            perimeter = cv2.arcLength(hull, True)
            for tolerance in (0.02, 0.035, 0.05, 0.07):
                approx = cv2.approxPolyDP(hull, tolerance * perimeter, True)
                if len(approx) <= 4:
                    break
            if len(approx) != 4 or not cv2.isContourConvex(approx):
                continue
            quad = _order_points(approx)
            key = tuple(np.rint(quad.ravel() / 6).astype(int))
            if key in seen:
                continue
            seen.add(key)
            quad = _snap_to_edges(grad_x, grad_y, quad)
            if quad is None or not np.isfinite(quad).all() or not _is_card_shape(quad):
                continue
            share = float(cv2.contourArea(quad)) / (height * width)
            # The operator aligns the card to a centred guide, so a rectangle
            # that does not cover the frame centre is background clutter.
            if not 0.015 <= share <= 0.96:
                continue
            if cv2.pointPolygonTest(quad, (width / 2, height / 2), False) < 0:
                continue
            support = _edge_support(grad_x, grad_y, quad)
            if support < 0.6:
                continue
            score = support ** 3 * math.sqrt(share)
            score *= math.exp(-1.2 * abs(math.log(_aspect(quad) / CARD_ASPECT)))
            if score > best_score:
                best, best_score = quad, score
    return None if best is None else best / scale


def find_document_quad(image: np.ndarray) -> np.ndarray | None:
    """Locate the identity card, or return None when no card edge is certain.

    Coarser scales are tried only when the finer one finds nothing: a badly
    defocused card has edges too soft to trace at full detail.
    """
    if image.ndim != 3 or min(image.shape[:2]) < 60:
        return None
    for size in (720, 480, 300):
        quad = _find_quad_at(image, size)
        if quad is not None:
            return quad.astype(np.float32)
    return None


def crop_identity_document(image: np.ndarray) -> np.ndarray:
    """Best-effort perspective crop of a card at its native resolution."""
    quad = find_document_quad(image)
    return image if quad is None else _warp(quad, image)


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


def enhance(gray: np.ndarray) -> np.ndarray:
    """Light denoise and moderate unsharp mask, scaled to the document width.

    Strong CLAHE, bilateral filtering and thresholding erased the thin strokes
    of webcam text and lowered OCR accuracy, so contrast is only stretched when
    the document really is flat.
    """
    width = gray.shape[1]
    if float(gray.std()) < 22:
        gray = cv2.createCLAHE(clipLimit=1.5, tileGridSize=(4, 4)).apply(gray)
    smooth = cv2.GaussianBlur(gray, (0, 0), max(0.6, width / 900))
    halo = cv2.GaussianBlur(smooth, (0, 0), max(1.2, width / 300))
    return cv2.addWeighted(smooth, 2.2, halo, -1.2, 0)


def _rotate(image: np.ndarray, rotation: int) -> np.ndarray:
    codes = {
        90: cv2.ROTATE_90_CLOCKWISE,
        180: cv2.ROTATE_180,
        270: cv2.ROTATE_90_COUNTERCLOCKWISE,
    }
    return cv2.rotate(image, codes[rotation]) if rotation in codes else image


def isolate_document(image: np.ndarray, quad: np.ndarray | None = None) -> np.ndarray:
    """Return the straightened card at OCR size, or the resized full frame."""
    if quad is None:
        quad = find_document_quad(image)
    if quad is None:
        return resize_for_ocr(image)
    edges = _edges_of(quad)
    portrait = np.hypot(*edges[0]) < np.hypot(*edges[1])
    width = int(OCR_CARD_WIDTH / CARD_ASPECT) if portrait else OCR_CARD_WIDTH
    # A small margin keeps characters printed close to the card edge.
    return _warp(quad, image, width=width, pad=0.02)


def prepare_document(document: np.ndarray, rotation: int = 0) -> dict[str, np.ndarray]:
    """Two independent renditions of one document, so reads can be compared."""
    gray = deskew(cv2.cvtColor(_rotate(document, rotation), cv2.COLOR_RGB2GRAY))
    return {"enhanced": enhance(gray), "gray": gray}


def prepare_variants(image_path: str, rotation: int = 0) -> dict[str, np.ndarray]:
    return prepare_document(isolate_document(load_image(image_path)), rotation)
