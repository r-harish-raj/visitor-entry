from __future__ import annotations

import base64
import io
import json
import time
import cv2
from datetime import date
from unittest import mock, skipUnless

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from PIL import Image

from visitors.models import VisitorEntry
from visitors.services import ocr_engine
from visitors.services.capture import CaptureImage
from visitors.services.scan_jobs import ScanUnavailable, get_store
from visitors.tests.test_ocr import _identity_card


def entry_data(**overrides):
    data = {
        "visitor_name": "Rajesh Kumar Sharma",
        "id_type": "PAN",
        "id_number": "ABCDE1234F",
        "contact_number": "9876543210",
        "date_of_birth": "1985-08-15",
        "gender": "MALE",
        "address": "12 Main Road, Bengaluru",
        "purpose_of_visit": "Contractor meeting",
        "person_to_meet": "Plant manager",
        "entry_date": date.today().isoformat(),
        "entry_time": "09:30",
        "details_verified": "on",
        "scan_job_id": "",
    }
    data.update(overrides)
    return data


class GateViewTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="operator", password="gate-test-password"
        )
        self.client.force_login(self.user)

    def _form_token(self, url_name="outside_entry"):
        self.client.get(reverse(url_name))
        tokens = self.client.session.get("entry_form_tokens", {})
        self.assertTrue(tokens, "Expected an entry form token in the session")
        return max(tokens.items(), key=lambda item: item[1]["created"])[0]

    def test_dashboard_requires_login(self):
        self.client.logout()
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response["Location"])

    def test_dashboard_counts_and_filters(self):
        VisitorEntry.objects.create(
            visitor_type=VisitorEntry.VisitorType.OUTSIDE,
            visitor_name="Outside Visitor",
            id_type=VisitorEntry.IdType.PAN,
            id_number="ABCDE1234F",
            contact_number="9876543210",
            purpose_of_visit="Delivery",
            person_to_meet="Stores",
            entry_date=date.today(),
        )
        VisitorEntry.objects.create(
            visitor_type=VisitorEntry.VisitorType.OTHER_MILL,
            visitor_name="Mill Visitor",
            mill_name="North Mill",
            id_type=VisitorEntry.IdType.PAN,
            id_number="PQRSX5678Z",
            contact_number="9876500000",
            purpose_of_visit="Meeting",
            person_to_meet="Accounts",
            entry_date=date.today(),
        )

        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["counts"], {"total": 2, "outside": 1, "other_mill": 1})

        response = self.client.get(reverse("dashboard"), {"type": "OTHER_MILL"})
        self.assertEqual(response.context["page_obj"].paginator.count, 1)
        self.assertContains(response, "Mill Visitor")
        self.assertNotContains(response, "Outside Visitor")

    def test_dashboard_masks_identity_numbers(self):
        VisitorEntry.objects.create(
            visitor_type=VisitorEntry.VisitorType.OUTSIDE,
            visitor_name="Masked Visitor",
            id_type=VisitorEntry.IdType.PAN,
            id_number="ABCDE1234F",
            contact_number="9876543210",
            purpose_of_visit="Delivery",
            person_to_meet="Stores",
            entry_date=date.today(),
        )
        response = self.client.get(reverse("dashboard"))
        self.assertContains(response, "XXXXX1234X")
        self.assertNotContains(response, "ABCDE1234F")

    def test_entry_pages_render_scan_station(self):
        for name, heading in (
            ("outside_entry", "Outside visitor entry"),
            ("other_mill_entry", "Other mill visitor entry"),
        ):
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, heading)
            self.assertContains(response, "Scan ID")
            self.assertContains(response, "Check camera")
            self.assertContains(response, "QR Scan")
            self.assertContains(response, "Combined Scan")
            self.assertContains(response, "data-qr-url")
            self.assertContains(response, "/static/js/scan.js?v=20261212-autofocus")
            self.assertContains(response, "camera-video")
            self.assertContains(response, "Camera report")
            for row in ("model", "resolution", "autofocus", "modes", "focus", "capture"):
                self.assertContains(response, f'id="report-{row}"')
            self.assertContains(response, "data-scan-field")

    def test_outside_entry_saves_with_form_token(self):
        token = self._form_token()
        response = self.client.post(
            reverse("outside_entry"),
            entry_data(form_token=token),
        )
        self.assertEqual(response.status_code, 302)
        entry = VisitorEntry.objects.get()
        self.assertEqual(entry.visitor_type, VisitorEntry.VisitorType.OUTSIDE)
        self.assertEqual(entry.id_number, "ABCDE1234F")
        self.assertEqual(entry.ocr_status, VisitorEntry.OCRStatus.NOT_SCANNED)
        self.assertRegex(entry.entry_id, r"^MG-\d{8}-0001$")

    def test_duplicate_form_submission_is_blocked(self):
        token = self._form_token()
        first = self.client.post(reverse("outside_entry"), entry_data(form_token=token))
        self.assertEqual(first.status_code, 302)
        second = self.client.post(reverse("outside_entry"), entry_data(form_token=token))
        self.assertEqual(second.status_code, 200)
        self.assertContains(second, "already submitted")
        self.assertEqual(VisitorEntry.objects.count(), 1)

    def test_other_mill_entry_requires_mill_and_saves(self):
        token = self._form_token("other_mill_entry")
        missing = self.client.post(
            reverse("other_mill_entry"), entry_data(form_token=token)
        )
        self.assertEqual(missing.status_code, 200)
        self.assertContains(missing, "Mill name is required")

        token = self._form_token("other_mill_entry")
        saved = self.client.post(
            reverse("other_mill_entry"),
            entry_data(form_token=token, mill_name="North Mill"),
        )
        self.assertEqual(saved.status_code, 302)
        entry = VisitorEntry.objects.get()
        self.assertEqual(entry.mill_name, "North Mill")
        self.assertEqual(entry.visitor_type, VisitorEntry.VisitorType.OTHER_MILL)

    def test_scanner_status_reports_browser_camera_and_ocr(self):
        with mock.patch(
            "visitors.views.ocr_engine.engine_info",
            return_value={
                "status": "READY",
                "available": True,
                "version": "5.4.0",
                "languages": ["eng", "osd"],
                "opencv_version": "5.1.0",
                "error": "",
            },
        ):
            response = self.client.get(reverse("scanner_status"))
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ready"])
        self.assertEqual(payload["camera"]["mode"], "browser")
        self.assertTrue(payload["camera"]["permission_required"])
        self.assertEqual(payload["ocr"]["status"], "READY")
        self.assertEqual(payload["ocr"]["version"], "5.4.0")
        self.assertIsNone(payload["active_job"])

    def test_scanner_status_reports_ocr_unavailable(self):
        with mock.patch(
            "visitors.views.ocr_engine.engine_info",
            return_value={
                "status": "NOT_INSTALLED",
                "available": False,
                "version": "",
                "languages": [],
                "opencv_version": "5.1.0",
                "error": "Tesseract OCR is not installed.",
            },
        ):
            response = self.client.get(reverse("scanner_status"))
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertFalse(payload["ready"])
        self.assertFalse(payload["ocr"]["available"])
        self.assertIn("not installed", payload["ocr"]["error"])

    def test_capture_rejects_missing_image(self):
        response = self.client.post(
            reverse("capture_scan"),
            data="{}",
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        payload = response.json()
        self.assertEqual(payload["code"], "MISSING_IMAGE")
        self.assertFalse(payload["ok"])

    def test_capture_rejects_unsupported_image_type(self):
        response = self.client.post(
            reverse("capture_scan"),
            data='{"image": "data:text/plain;base64,AAAA"}',
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 415)
        self.assertEqual(response.json()["code"], "UNSUPPORTED_IMAGE_TYPE")

    def test_capture_starts_ocr_job_from_validated_image(self):
        job = mock.Mock()
        job.id = "capturejob123"
        job.public.return_value = {"job_id": "capturejob123", "status": "QUEUED"}
        store = mock.Mock()
        store.start_capture.return_value = job
        capture = CaptureImage(
            data=b"\x89PNG\r\n\x1a\n", width=1280, height=720, source_label="Test Webcam"
        )
        with (
            mock.patch("visitors.views.get_store", return_value=store),
            mock.patch("visitors.views.decode_capture", return_value=capture),
        ):
            response = self.client.post(
                reverse("capture_scan"),
                data='{"image": "data:image/jpeg;base64,AAAA"}',
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 202)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["job"]["job_id"], "capturejob123")
        store.start_capture.assert_called_once()
        kwargs = store.start_capture.call_args.kwargs
        self.assertEqual(kwargs["image_bytes"], capture.data)
        self.assertEqual(kwargs["source_label"], "Test Webcam")

    def test_capture_reports_ocr_unavailable(self):
        store = mock.Mock()
        store.start_capture.side_effect = ScanUnavailable("Tesseract OCR is unavailable.")
        capture = CaptureImage(data=b"png", width=1280, height=720)
        with (
            mock.patch("visitors.views.get_store", return_value=store),
            mock.patch("visitors.views.decode_capture", return_value=capture),
        ):
            response = self.client.post(
                reverse("capture_scan"),
                data='{"image": "data:image/jpeg;base64,AAAA"}',
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 503)
        payload = response.json()
        self.assertEqual(payload["code"], "OCR_UNAVAILABLE")
        self.assertIn("unavailable", payload["error"])

    def test_retired_wia_start_endpoint_is_gone(self):
        response = self.client.post(reverse("start_scan"), {"dpi": "300"})
        self.assertEqual(response.status_code, 410)
        payload = response.json()
        self.assertEqual(payload["code"], "WIA_RETIRED")
        self.assertIn("webcam", payload["error"].lower())


@skipUnless(
    ocr_engine.engine_info()["available"],
    "Tesseract OCR is not installed on this machine.",
)
class CaptureOcrFlowTests(TestCase):
    """Real capture endpoint -> OpenCV -> Tesseract -> mapped fields."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="capture-operator", password="gate-test-password"
        )
        self.client.force_login(self.user)

    def _synthetic_capture(self) -> str:
        image, self.aadhaar = _identity_card()
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")

    def test_webcam_style_capture_runs_real_ocr_and_returns_fields(self):
        response = self.client.post(
            reverse("capture_scan"),
            data=json.dumps(
                {
                    "image": self._synthetic_capture(),
                    "source_label": "Synthetic webcam frame",
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 202)
        job_id = response.json()["job"]["job_id"]

        deadline = time.time() + 90
        job = {}
        while time.time() < deadline:
            status_response = self.client.get(reverse("scan_status", args=[job_id]))
            self.assertEqual(status_response.status_code, 200)
            job = status_response.json()["job"]
            if job["status"] in {"COMPLETED", "FAILED", "CANCELLED"}:
                break
            time.sleep(0.4)

        self.assertEqual(job.get("status"), "COMPLETED", job.get("error", job))
        self.assertIn(job["ocr_status"], {"SUCCESS", "PARTIAL"})
        self.assertGreater(job["confidence"], 40)
        fields = job["fields"]
        self.assertIn("RAJESH", fields["visitor_name"].upper())
        self.assertEqual(fields["id_number"], self.aadhaar)
        self.assertEqual(fields["date_of_birth"], "1985-08-15")
        self.assertEqual(fields["gender"], "MALE")
        self.assertIn("JAYANAGAR", fields["address"].upper())
        self.assertEqual(fields["id_type"], "AADHAAR")

        preview = self.client.get(job["preview_url"])
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview["Content-Type"], "image/png")
        self.assertIn("no-store", preview["Cache-Control"])
        preview.close()

        store = get_store()
        owned = store.get_owned(job_id, self.user.id, self.client.session.session_key)
        if owned:
            store.release(owned)

    def test_combined_webcam_capture_decodes_qr_and_runs_real_ocr(self):
        image, self.aadhaar = _identity_card()
        payload = json.dumps({
            "format": "millgate.identity.v1",
            "fields": {
                "visitor_name": "RAJESH KUMAR SHARMA",
                "id_type": "AADHAAR",
                "id_number": self.aadhaar,
                "date_of_birth": "1985-08-15",
                "gender": "MALE",
            },
        })
        qr_code = cv2.QRCodeEncoder_create().encode(payload)
        qr_code = cv2.copyMakeBorder(
            qr_code, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255
        )
        qr_code = cv2.resize(qr_code, (300, 300), interpolation=cv2.INTER_NEAREST)
        image.paste(Image.fromarray(qr_code).convert("RGB"), (1280, 680))
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        data_url = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")

        response = self.client.post(
            reverse("capture_scan"),
            data=json.dumps({"image": data_url, "scan_mode": "COMBINED"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 202)
        job_id = response.json()["job"]["job_id"]

        deadline = time.time() + 90
        job = {}
        while time.time() < deadline:
            status_response = self.client.get(reverse("scan_status", args=[job_id]))
            self.assertEqual(status_response.status_code, 200)
            job = status_response.json()["job"]
            if job["status"] in {"COMPLETED", "FAILED", "CANCELLED"}:
                break
            time.sleep(0.4)

        self.assertEqual(job.get("status"), "COMPLETED", job.get("error", job))
        self.assertEqual(job["qr"]["status"], "DECODED")
        self.assertIn("RAJESH", job["fields"]["visitor_name"].upper())
        self.assertEqual(job["fields"]["id_number"], self.aadhaar)
        self.assertEqual(job["conflicts"], [])
        store = get_store()
        owned = store.get_owned(job_id, self.user.id, self.client.session.session_key)
        if owned:
            store.release(owned)

    def test_combined_scan_falls_back_to_ocr_when_qr_is_absent(self):
        response = self.client.post(
            reverse("capture_scan"),
            data=json.dumps({
                "image": self._synthetic_capture(),
                "scan_mode": "COMBINED",
            }),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 202)
        job_id = response.json()["job"]["job_id"]
        deadline = time.time() + 90
        job = {}
        while time.time() < deadline:
            response = self.client.get(reverse("scan_status", args=[job_id]))
            self.assertEqual(response.status_code, 200)
            job = response.json()["job"]
            if job["status"] in {"COMPLETED", "FAILED", "CANCELLED"}:
                break
            time.sleep(0.4)
        self.assertEqual(job.get("status"), "COMPLETED", job.get("error", job))
        self.assertEqual(job["qr"]["status"], "NOT_FOUND")
        self.assertIn(job["ocr_status"], {"SUCCESS", "PARTIAL"})
        self.assertEqual(job["fields"]["id_number"], self.aadhaar)
        store = get_store()
        owned = store.get_owned(job_id, self.user.id, self.client.session.session_key)
        if owned:
            store.release(owned)

    def test_other_operator_cannot_read_capture_or_preview(self):
        response = self.client.post(
            reverse("capture_scan"),
            data=json.dumps({"image": self._synthetic_capture()}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 202)
        job = response.json()["job"]
        owner_session_key = self.client.session.session_key

        other = get_user_model().objects.create_user(
            username="other-operator", password="gate-test-password"
        )
        self.client.force_login(other)
        self.assertEqual(
            self.client.get(reverse("scan_status", args=[job["job_id"]])).status_code, 404
        )
        self.assertEqual(
            self.client.get(reverse("scan_image", args=[job["job_id"]])).status_code, 404
        )

        # Wait on the in-process job directly; ownership is bound to the
        # operator and session that started the capture.
        store = get_store()
        deadline = time.time() + 90
        owned = store.get_owned(job["job_id"], self.user.id, owner_session_key)
        while owned and not owned.terminal and time.time() < deadline:
            time.sleep(0.4)
        if owned:
            store.release(owned)
