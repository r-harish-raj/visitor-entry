from __future__ import annotations

import base64
import io
import json

import numpy as np
from django.test import RequestFactory, SimpleTestCase, override_settings
from PIL import Image, ImageDraw, ImageFilter

from visitors.services import preprocess
from visitors.services.capture import (
    CaptureValidationError,
    check_frame,
    decode_capture,
    measure_sharpness,
)
from visitors.tests.test_ocr import _font


def _data_url(image: Image.Image, fmt: str = "PNG") -> str:
    buffer = io.BytesIO()
    image.save(buffer, format=fmt)
    mime = "jpeg" if fmt.upper() == "JPEG" else fmt.lower()
    return "data:image/%s;base64,%s" % (
        mime,
        base64.b64encode(buffer.getvalue()).decode("ascii"),
    )


def _document_image(width: int = 1000, height: int = 700) -> Image.Image:
    """A page of print that fills the frame."""
    image = Image.new("RGB", (width, height), (210, 210, 210))
    draw = ImageDraw.Draw(image)
    for index in range(6):
        draw.text(
            (70, 70 + index * 95), "PRINTED DOCUMENT LINE %d" % index,
            fill=(40, 40, 40), font=_font(44),
        )
    return image


def webcam_frame(card_width: int = 420, card_blur: float = 0.0, light: float = 1.0) -> Image.Image:
    """A card held in front of a sharp, busy background in a 720p frame."""
    rng = np.random.default_rng(5)
    frame = Image.new("RGB", (1280, 720), (120, 124, 130))
    draw = ImageDraw.Draw(frame)
    for _ in range(70):
        x, y = int(rng.integers(0, 1200)), int(rng.integers(0, 660))
        size = rng.integers(20, 130, 2)
        draw.rectangle(
            [x, y, x + int(size[0]), y + int(size[1])],
            outline=tuple(int(v) for v in rng.integers(20, 90, 3)), width=2,
        )
        draw.text((x, y), "BACKGROUND", fill=(20, 20, 20), font=_font(18))

    card = Image.new("RGB", (856, 540), (238, 238, 232))
    pen = ImageDraw.Draw(card)
    for index, text in enumerate((
        "GOVERNMENT OF INDIA", "Rajesh Kumar Sharma", "DOB: 15/08/1985", "Male", "9345 6789 0127",
    )):
        pen.text((60, 50 + index * 92), text, fill=(25, 25, 25), font=_font(46))
    height = round(card_width * 540 / 856)
    card = card.resize((card_width, height), Image.LANCZOS)
    left, top = (1280 - card_width) // 2, (720 - height) // 2
    layer, mask = Image.new("RGB", frame.size, (238, 238, 232)), Image.new("L", frame.size, 0)
    layer.paste(card, (left, top))
    mask.paste(255, (left, top, left + card_width, top + height))
    if card_blur:
        layer = layer.filter(ImageFilter.GaussianBlur(card_blur))
        mask = mask.filter(ImageFilter.GaussianBlur(card_blur))
    frame.paste(layer, (0, 0), mask)
    return frame.point(lambda value: int(value * light))


GUIDE = {"x": 0.34, "y": 0.30, "width": 0.32, "height": 0.40}


def _textured_document(width: int = 1200, height: int = 800) -> Image.Image:
    """Fine print-like rows so defocus measurably reduces sharpness."""
    image = Image.new("RGB", (width, height), (205, 203, 196))
    draw = ImageDraw.Draw(image)
    for y in range(50, height - 40, 16):
        draw.line([(60, y), (width - 60, y)], fill=(30, 30, 30), width=3)
    return image


class CaptureValidationTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()

    def _post(self, image_value: str, content_type: str = "application/json"):
        return self.factory.post(
            "/visitors/api/capture/",
            data=json.dumps({"image": image_value, "source_label": "Unit Test"}),
            content_type=content_type,
        )

    def test_valid_png_capture_is_normalised_to_png(self):
        request = self._post(_data_url(_document_image()))
        capture = decode_capture(request)
        self.assertEqual(capture.width, 1000)
        self.assertEqual(capture.height, 700)
        self.assertEqual(capture.source_label, "Unit Test")
        self.assertEqual(capture.data[:8], b"\x89PNG\r\n\x1a\n")

    def test_valid_jpeg_capture_is_accepted(self):
        request = self._post(_data_url(_document_image(), "JPEG"))
        capture = decode_capture(request)
        self.assertEqual(capture.width, 1000)
        self.assertEqual(capture.data[:8], b"\x89PNG\r\n\x1a\n")

    def test_capture_smaller_than_minimum_is_rejected(self):
        request = self._post(_data_url(_document_image(300, 200)))
        with self.assertRaises(CaptureValidationError) as raised:
            decode_capture(request)
        self.assertEqual(raised.exception.code, "IMAGE_TOO_SMALL")
        self.assertEqual(raised.exception.status, 422)

    def test_capture_too_dark_is_rejected(self):
        dark = Image.new("RGB", (1000, 700), (4, 4, 4))
        request = self._post(_data_url(dark))
        with self.assertRaises(CaptureValidationError) as raised:
            decode_capture(request)
        self.assertEqual(raised.exception.code, "CAPTURE_TOO_DARK")
        self.assertEqual(raised.exception.status, 422)

    def test_empty_frame_is_reported_as_no_document(self):
        flat = Image.new("RGB", (1000, 700), (128, 128, 128))
        request = self._post(_data_url(flat))
        with self.assertRaises(CaptureValidationError) as raised:
            decode_capture(request)
        self.assertEqual(raised.exception.code, "DOCUMENT_NOT_DETECTED")

    def test_heavily_blurred_document_is_rejected(self):
        blurred = _textured_document().filter(ImageFilter.GaussianBlur(radius=4))
        request = self._post(_data_url(blurred))
        with self.assertRaises(CaptureValidationError) as raised:
            decode_capture(request)
        self.assertEqual(raised.exception.code, "DOCUMENT_TOO_BLURRY")
        self.assertEqual(raised.exception.status, 422)

    def test_sharp_capture_reports_quality_metrics(self):
        request = self._post(_data_url(_textured_document()))
        capture = decode_capture(request)
        self.assertGreater(capture.quality["sharpness"], 28)
        self.assertEqual(capture.quality["document_width"] > 0, True)
        self.assertIn("brightness", capture.quality)
        self.assertIn("contrast", capture.quality)
        self.assertIn("glare", capture.quality)
        self.assertIsInstance(capture.quality["document_detected"], bool)

    def test_unsupported_data_url_is_rejected(self):
        request = self._post("data:image/gif;base64,R0lGODlhAQABAAAAACw=")
        with self.assertRaises(CaptureValidationError) as raised:
            decode_capture(request)
        self.assertEqual(raised.exception.code, "UNSUPPORTED_IMAGE_TYPE")
        self.assertEqual(raised.exception.status, 415)

    def test_missing_image_is_rejected(self):
        request = self.factory.post(
            "/visitors/api/capture/",
            data="{}",
            content_type="application/json",
        )
        with self.assertRaises(CaptureValidationError) as raised:
            decode_capture(request)
        self.assertEqual(raised.exception.code, "MISSING_IMAGE")

    @override_settings(CAMERA_MAX_IMAGE_BYTES=64)
    def test_oversized_capture_is_rejected_before_decode(self):
        request = self._post(_data_url(_document_image()))
        with self.assertRaises(CaptureValidationError) as raised:
            decode_capture(request)
        self.assertEqual(raised.exception.code, "IMAGE_TOO_LARGE")
        self.assertEqual(raised.exception.status, 413)

    def test_unsupported_request_content_type_is_rejected(self):
        request = self.factory.post(
            "/visitors/api/capture/",
            data="not-an-image",
            content_type="text/plain",
        )
        with self.assertRaises(CaptureValidationError) as raised:
            decode_capture(request)
        self.assertEqual(raised.exception.code, "UNSUPPORTED_REQUEST")
        self.assertEqual(raised.exception.status, 415)


class DocumentFocusTests(SimpleTestCase):
    """The reported fault: a sharp background must never hide a blurred card."""

    def _decode(self, image: Image.Image, **extra):
        body = {"image": _data_url(image), "source_label": "Unit Test", **extra}
        return decode_capture(RequestFactory().post(
            "/visitors/api/capture/", data=json.dumps(body), content_type="application/json",
        ))

    def _rejection(self, image: Image.Image, **extra) -> CaptureValidationError:
        with self.assertRaises(CaptureValidationError) as raised:
            self._decode(image, **extra)
        return raised.exception

    def test_blurred_card_on_sharp_background_is_rejected(self):
        error = self._rejection(webcam_frame(card_blur=4.0), guide=GUIDE)
        self.assertEqual(error.code, "DOCUMENT_TOO_BLURRY")
        self.assertLess(error.quality["sharpness"], 12)

    def test_sharp_card_is_located_and_accepted(self):
        capture = self._decode(webcam_frame(), guide=GUIDE)
        self.assertTrue(capture.quality["document_detected"])
        self.assertAlmostEqual(capture.quality["document_width"], 420, delta=12)
        corners = capture.document_quad
        self.assertAlmostEqual(float(corners[:, 0].mean()), 640, delta=8)
        self.assertAlmostEqual(float(corners[:, 1].mean()), 360, delta=8)

    def test_card_at_fixed_focus_distance_is_not_called_too_small(self):
        capture = self._decode(webcam_frame(card_width=320), guide=GUIDE)
        self.assertGreater(capture.quality["sharpness"], 12)

    def test_tiny_card_is_rejected(self):
        error = self._rejection(webcam_frame(card_width=170))
        self.assertEqual(error.code, "DOCUMENT_TOO_SMALL")

    def test_dark_card_is_rejected_for_lighting(self):
        error = self._rejection(webcam_frame(light=0.15), guide=GUIDE)
        self.assertEqual(error.code, "CAPTURE_TOO_DARK")

    def _live(self, image: Image.Image) -> dict:
        body = {"image": _data_url(image), "guide": GUIDE}
        return check_frame(RequestFactory().post(
            "/visitors/api/capture/check/", data=json.dumps(body), content_type="application/json",
        ))

    def test_live_check_reports_focus_and_fine_print_width(self):
        ready = self._live(webcam_frame())
        self.assertEqual((ready["status"], ready["code"]), ("READY", ""))
        self.assertGreater(ready["quality"]["document_width"], ready["fine_print_width"])

        blurred = self._live(webcam_frame(card_blur=4.0))
        self.assertEqual((blurred["status"], blurred["code"]), ("BLURRY", "DOCUMENT_TOO_BLURRY"))
        self.assertEqual(blurred["fine_print_width"], ready["fine_print_width"])

    def test_small_print_advice_does_not_change_the_capture_gate(self):
        # A sharp 320 px card is advised to move closer, but is still accepted.
        result = self._live(webcam_frame(card_width=320))
        self.assertLess(result["quality"]["document_width"], result["fine_print_width"])
        self.assertEqual(result["code"], "")

    def test_malformed_guide_is_ignored(self):
        for guide in ("bad", {"x": "a"}, {"x": 2, "y": 0, "width": 1, "height": 1}, [1, 2]):
            with self.subTest(guide=guide):
                self.assertTrue(self._decode(webcam_frame(), guide=guide).data)

    def test_sharpness_falls_steadily_with_defocus(self):
        scores = []
        for blur in (0.0, 1.0, 2.0, 3.0, 5.0):
            rgb = np.asarray(webcam_frame(card_blur=blur))
            scores.append(measure_sharpness(rgb[245:475, 440:840].mean(axis=2).astype(np.uint8)))
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_scuffed_empty_wall_is_not_called_blurry(self):
        rng = np.random.default_rng(4)
        wall = Image.new("RGB", (1280, 720), (170, 168, 160))
        draw = ImageDraw.Draw(wall)
        for _ in range(250):
            x, y = int(rng.integers(0, 1200)), int(rng.integers(0, 700))
            draw.line([(x, y), (x + int(rng.integers(15, 70)), y)], fill=(155, 153, 146), width=2)
        error = self._rejection(wall.filter(ImageFilter.GaussianBlur(1)), guide=GUIDE)
        self.assertEqual(error.code, "DOCUMENT_NOT_DETECTED")

    def test_background_rectangles_are_not_mistaken_for_a_card(self):
        empty = np.asarray(webcam_frame(card_width=2))
        self.assertIsNone(preprocess.find_document_quad(empty))
