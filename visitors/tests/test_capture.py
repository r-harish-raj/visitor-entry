from __future__ import annotations

import base64
import io
import json

from django.test import RequestFactory, SimpleTestCase, override_settings
from PIL import Image, ImageDraw, ImageFilter

from visitors.services.capture import CaptureValidationError, decode_capture


def _data_url(image: Image.Image, fmt: str = "PNG") -> str:
    buffer = io.BytesIO()
    image.save(buffer, format=fmt)
    mime = "jpeg" if fmt.upper() == "JPEG" else fmt.lower()
    return "data:image/%s;base64,%s" % (
        mime,
        base64.b64encode(buffer.getvalue()).decode("ascii"),
    )


def _document_image(width: int = 1000, height: int = 700, gray: int = 210) -> Image.Image:
    image = Image.new("RGB", (width, height), (gray, gray, gray))
    draw = ImageDraw.Draw(image)
    for index in range(6):
        draw.rectangle(
            [70, 70 + index * 90, width - 70, 120 + index * 90],
            fill=(40, 40, 40) if gray > 100 else (gray + 40, gray + 40, gray + 40),
        )
    return image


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

    def test_uniform_capture_is_rejected_for_low_contrast(self):
        flat = Image.new("RGB", (1000, 700), (128, 128, 128))
        request = self._post(_data_url(flat))
        with self.assertRaises(CaptureValidationError) as raised:
            decode_capture(request)
        self.assertEqual(raised.exception.code, "CAPTURE_LOW_CONTRAST")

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
        self.assertGreater(capture.quality["sharpness"], 45)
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
