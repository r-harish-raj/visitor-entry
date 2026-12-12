from __future__ import annotations

import base64
import json

import cv2
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from visitors.services import qr
from visitors.verhoeff import verhoeff_checksum


def _payload(**overrides):
    base = "93456789012"
    fields = {
        "visitor_name": "Synthetic Test Visitor",
        "id_type": "AADHAAR",
        "id_number": base + verhoeff_checksum(base),
        "date_of_birth": "1985-08-15",
        "gender": "MALE",
        "address": "12 Test Road, Bengaluru",
    }
    fields.update(overrides)
    return json.dumps({"format": qr.SUPPORTED_FORMAT, "fields": fields})


def _qr_png(payload: str) -> bytes:
    encoded = cv2.QRCodeEncoder_create().encode(payload)
    encoded = cv2.copyMakeBorder(encoded, 24, 24, 24, 24, cv2.BORDER_CONSTANT, value=255)
    encoded = cv2.resize(encoded, None, fx=5, fy=5, interpolation=cv2.INTER_NEAREST)
    ok, image = cv2.imencode(".png", encoded)
    if not ok:
        raise AssertionError("OpenCV could not encode the synthetic QR test image")
    return image.tobytes()


class QrPayloadTests(TestCase):
    def test_supported_payload_extracts_validated_fields(self):
        result = qr.parse_payload(_payload())
        self.assertEqual(result["status"], "DECODED")
        self.assertEqual(result["format"], "millgate.identity.v1")
        self.assertEqual(result["fields"]["visitor_name"], "Synthetic Test Visitor")
        self.assertEqual(result["fields"]["date_of_birth"], "1985-08-15")
        self.assertEqual(len(result["fields"]["id_number"]), 12)

    def test_protected_identity_payload_is_reported_without_decryption(self):
        result = qr.parse_payload("UIDAI AADHAAR ENCRYPTED SECURE QR DATA")
        self.assertEqual(result["status"], "UNSUPPORTED_FORMAT")
        self.assertTrue(all(not value for value in result["fields"].values()))

    def test_urls_and_arbitrary_json_are_not_treated_as_identity(self):
        result = qr.parse_payload("https://example.invalid/identity?id=123")
        self.assertEqual(result["status"], "UNSUPPORTED_FORMAT")
        result = qr.parse_payload('{"name":"Do not trust this"}')
        self.assertEqual(result["status"], "UNSUPPORTED_FORMAT")

    def test_invalid_identity_values_are_left_blank(self):
        result = qr.parse_payload(
            _payload(visitor_name="Test99", id_number="123", date_of_birth="2099-01-01")
        )
        self.assertEqual(result["fields"]["visitor_name"], "")
        self.assertEqual(result["fields"]["id_number"], "")
        self.assertEqual(result["fields"]["date_of_birth"], "")
        self.assertTrue(result["warnings"])

    def test_oversized_payload_is_rejected(self):
        with self.assertRaises(qr.QrPayloadError) as raised:
            qr.parse_payload("x" * (qr.MAX_QR_PAYLOAD_CHARS + 1))
        self.assertEqual(raised.exception.code, "QR_PAYLOAD_TOO_LARGE")

    def test_duplicate_json_keys_are_rejected(self):
        with self.assertRaises(qr.QrPayloadError):
            qr.parse_payload(
                '{"format":"millgate.identity.v1","format":"millgate.identity.v1","fields":{}}'
            )

    def test_opencv_decodes_real_synthetic_qr_image(self):
        result = qr.decode_image(_qr_png(_payload()))
        self.assertEqual(result["status"], "DECODED")
        self.assertEqual(result["fields"]["visitor_name"], "Synthetic Test Visitor")
        self.assertGreater(result["bounds"]["width"], 0)
        self.assertGreater(result["bounds"]["height"], 0)

    def test_qr_and_ocr_conflicts_are_reported_and_not_selected(self):
        qr_fields = qr.parse_payload(_payload(visitor_name="QR Name"))["fields"]
        ocr_fields = {"visitor_name": "OCR Name", "id_number": qr_fields["id_number"]}
        fields, conflicts = qr.combine_fields(
            {"fields": qr_fields}, {"fields": ocr_fields}
        )
        self.assertEqual(fields["visitor_name"], "")
        self.assertEqual(fields["id_number"], qr_fields["id_number"])
        self.assertEqual(conflicts[0]["field"], "visitor_name")


class QrEndpointTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="qr-operator", password="gate-test-password"
        )
        self.client.force_login(self.user)

    def test_payload_endpoint_returns_validated_fields(self):
        response = self.client.post(
            reverse("qr_scan"),
            data=json.dumps({"payload": _payload()}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["qr"]["status"], "DECODED")
        self.assertEqual(
            response.json()["qr"]["fields"]["visitor_name"], "Synthetic Test Visitor"
        )

    def test_image_endpoint_decodes_synthetic_qr(self):
        image = _qr_png(_payload())
        image_url = "data:image/png;base64," + base64.b64encode(image).decode("ascii")
        response = self.client.post(
            reverse("qr_scan"),
            data=json.dumps({"image": image_url}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["qr"]["status"], "DECODED")

    def test_qr_endpoint_requires_login(self):
        self.client.logout()
        response = self.client.post(
            reverse("qr_scan"),
            data=json.dumps({"payload": _payload()}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 302)
