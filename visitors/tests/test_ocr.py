from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
from django.test import SimpleTestCase
from PIL import Image, ImageDraw, ImageFont

from visitors.services import ocr, ocr_engine, preprocess
from visitors.verhoeff import verhoeff_checksum


def _font(size: int) -> ImageFont.FreeTypeFont:
    for candidate in (
        r"C:\Windows\Fonts\arial.ttf",
        r"C:\Windows\Fonts\calibri.ttf",
        r"C:\Windows\Fonts\segoeui.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ):
        if Path(candidate).is_file():
            return ImageFont.truetype(candidate, size)
    return ImageFont.load_default()


def _identity_card() -> Image.Image:
    base = "93456789012"
    aadhaar = base + verhoeff_checksum(base)
    image = Image.new("RGB", (1600, 1000), "white")
    draw = ImageDraw.Draw(image)
    title = _font(52)
    body = _font(46)
    lines = [
        ("GOVERNMENT OF INDIA", title),
        ("NAME: RAJESH KUMAR SHARMA", body),
        ("DATE OF BIRTH: 15/08/1985", body),
        ("GENDER: MALE", body),
        ("AADHAAR: " + " ".join([aadhaar[:4], aadhaar[4:8], aadhaar[8:]]), body),
        ("ADDRESS: 12 MAIN ROAD, JAYANAGAR", body),
        ("BENGALURU, KARNATAKA 560041", body),
    ]
    y = 120
    for text, font in lines:
        draw.text((110, y), text, fill="black", font=font)
        y += 98
    return image, aadhaar


class RealOcrPipelineTests(SimpleTestCase):
    @unittest.skipUnless(
        ocr_engine.engine_info()["available"],
        "Tesseract OCR is not installed on this machine.",
    )
    def test_real_tesseract_reads_generated_identity_card(self):
        image, aadhaar = _identity_card()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "identity.png"
            image.save(path, format="PNG")
            result = ocr.process_document(str(path))

        fields = result["fields"]
        self.assertIn(result["ocr_status"], {"SUCCESS", "PARTIAL"})
        self.assertGreater(result["confidence"], 40)
        self.assertIn("RAJESH", fields["visitor_name"].upper())
        self.assertEqual(fields["id_number"], aadhaar)
        self.assertEqual(fields["date_of_birth"], "1985-08-15")
        self.assertEqual(fields["gender"], "MALE")
        self.assertIn("JAYANAGAR", fields["address"].upper())
        self.assertEqual(result["engine"]["name"], "Tesseract OCR")

    @unittest.skipUnless(
        ocr_engine.engine_info()["available"],
        "Tesseract OCR is not installed on this machine.",
    )
    def test_unreadable_document_is_reported_not_invented(self):
        image = Image.new("RGB", (1200, 800), "white")
        draw = ImageDraw.Draw(image)
        draw.text((80, 80), "### /// === ___", fill="black", font=_font(70))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "blank.png"
            image.save(path, format="PNG")
            result = ocr.process_document(str(path))
        self.assertEqual(result["ocr_status"], "FAILED")
        self.assertEqual(result["fields"]["visitor_name"], "")
        self.assertEqual(result["fields"]["id_number"], "")
        self.assertTrue(result["warnings"])


def _read(text: str, confidence: float, variant: str) -> ocr_engine.OcrResult:
    lines = [
        ocr_engine.OcrLine([(word, confidence) for word in row.split()], (0, 40 * i, 300, 40 * i + 30))
        for i, row in enumerate(text.split("\n"))
    ]
    return ocr_engine.OcrResult(text, confidence, 6, variant, lines)


class CrossCheckTests(SimpleTestCase):
    """Uncertain readings stay blank; nothing is guessed."""

    variants = {"gray": np.full((400, 600), 255, np.uint8)}

    def _merge(self, *reads, reread=""):
        with mock.patch.object(
            ocr_engine, "read_line", return_value=ocr_engine.OcrResult(reread, 90, 7, "line")
        ):
            return ocr._merge_reads(list(reads), self.variants)

    def test_failed_aadhaar_checksum_leaves_the_number_blank(self):
        text = "Aadhaar\nRajesh Kumar\nDOB: 15/08/1985\n9345 6789 0120"
        merged = self._merge(_read(text, 92, "enhanced"), _read(text, 92, "gray"))
        self.assertEqual(merged["fields"]["id_number"], "")
        self.assertIn("checksum", " ".join(merged["warnings"]))

    def test_line_reread_recovers_a_valid_aadhaar_number(self):
        base = "93456789012"
        good = base + verhoeff_checksum(base)
        text = "Aadhaar\nRajesh Kumar\n9345 6789 0120"
        merged = self._merge(_read(text, 92, "enhanced"), reread=good)
        self.assertEqual(merged["fields"]["id_number"], good)

    def test_disagreeing_low_confidence_names_are_left_blank(self):
        merged = self._merge(
            _read("Aadhaar\nRajosh Kumor\nDOB: 15/08/1985", 40, "enhanced"),
            _read("Aadhaar\nBajesh Kumaz\nDOB: 15/08/1985", 38, "gray"),
        )
        self.assertEqual(merged["fields"]["visitor_name"], "")

    def test_agreeing_reads_are_accepted(self):
        text = "Aadhaar\nRajesh Kumar\nDOB: 15/08/1985\nMale"
        merged = self._merge(_read(text, 85, "enhanced"), _read(text, 80, "gray"))
        self.assertEqual(merged["fields"]["visitor_name"], "Rajesh Kumar")
        self.assertEqual(merged["fields"]["date_of_birth"], "1985-08-15")
        self.assertEqual(merged["fields"]["gender"], "MALE")


class PreprocessTests(SimpleTestCase):
    def test_opencv_contour_shape_is_ordered_correctly(self):
        points = np.array(
            [
                [[10, 10]],
                [[410, 12]],
                [[408, 262]],
                [[12, 260]],
            ],
            dtype=np.int32,
        )
        rect = preprocess._order_points(points)
        self.assertEqual(rect.shape, (4, 2))
        self.assertListEqual(rect[0].tolist(), [10.0, 10.0])
        self.assertListEqual(rect[2].tolist(), [408.0, 262.0])

    def test_crop_identity_document_handles_bordered_card(self):
        image = np.full((900, 1400, 3), 225, dtype=np.uint8)
        cv2.rectangle(image, (90, 110), (1310, 790), (20, 20, 20), 6)
        cropped = preprocess.crop_identity_document(image)
        self.assertGreater(cropped.shape[0], 50)
        self.assertGreater(cropped.shape[1], 50)

    def test_variants_are_generated_for_real_image(self):
        image = Image.new("RGB", (900, 600), "white")
        draw = ImageDraw.Draw(image)
        draw.text((60, 60), "TEST IDENTIFICATION", fill="black", font=_font(38))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.png"
            image.save(path, format="PNG")
            variants = preprocess.prepare_variants(str(path))
        self.assertTrue(variants)
        for variant in variants.values():
            self.assertGreater(variant.shape[0], 50)
            self.assertGreater(variant.shape[1], 50)
