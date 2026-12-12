"""In-process capture jobs: browser webcam image followed by OCR.

The browser acquires the identity-document photo with ``getUserMedia`` and
posts it to Django. This manager stores the image only for the lifetime of the
job, runs the existing OpenCV/Tesseract pipeline, and exposes staged progress
to the entry page. The legacy WIA acquisition path is retained below for
deployments that still use the localhost bridge, but the webcam workflow never
calls it.
"""
from __future__ import annotations

import base64
import logging
import shutil
import threading
import time
import uuid
from pathlib import Path

from django.conf import settings

from . import ocr, ocr_engine, qr, scanner_client
from .scanner_client import ScannerServiceError, ScannerServiceUnavailable

logger = logging.getLogger(__name__)

TERMINAL = {"COMPLETED", "FAILED", "CANCELLED"}


class ScanBusy(RuntimeError):
    def __init__(self, job_id: str, message: str):
        super().__init__(message)
        self.job_id = job_id


class ScanUnavailable(RuntimeError):
    def __init__(self, message: str, diagnostics: dict | None = None):
        super().__init__(message)
        self.diagnostics = diagnostics or {}


class ScanJob:
    def __init__(self, user_id: int, session_key: str, device_id: str = "", device_name: str = ""):
        self.id = uuid.uuid4().hex
        self.user_id = user_id
        self.session_key = session_key
        self.device_id = device_id
        self.device_name = device_name
        self.status = "QUEUED"
        self.stage = "QUEUED"
        self.progress = 2
        self.message = "Preparing scanner"
        self.error = ""
        self.error_code = ""
        self.scanner_job_id = ""
        self.result: dict | None = None
        self.qr_result: dict | None = None
        self.created_at = time.time()
        self.completed_at: float | None = None
        self.cancel_event = threading.Event()
        self.consumed = False
        self.image_path: Path | None = None
        self.lock = threading.Lock()

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL

    def public(self, include_result: bool = True) -> dict:
        with self.lock:
            payload = {
                "job_id": self.id,
                "status": self.status,
                "stage": self.stage,
                "progress": self.progress,
                "message": self.message,
                "error": self.error,
                "error_code": self.error_code,
                "device_name": self.device_name,
                "has_image": bool(self.image_path and self.image_path.exists()),
                "created_at": self.created_at,
                "completed_at": self.completed_at,
            }
            if include_result and self.status == "COMPLETED" and self.result:
                payload.update({
                    "fields": self.result["fields"],
                    "ocr_status": self.result["ocr_status"],
                    "confidence": self.result["confidence"],
                    "warnings": self.result["warnings"],
                    "document_type": self.result["document_type"],
                    "raw_text": self.result["raw_text"],
                    "engine": self.result.get("engine", {}),
                    "rotation": self.result.get("rotation", 0),
                    "qr": self.result.get("qr"),
                    "conflicts": self.result.get("conflicts", []),
                })
            return payload


class ScanJobStore:
    def __init__(self):
        self._jobs: dict[str, ScanJob] = {}
        self._lock = threading.RLock()

    def _cleanup(self):
        cutoff = time.time() - settings.SCAN_JOB_TTL_SECONDS
        with self._lock:
            stale = [
                job_id
                for job_id, job in self._jobs.items()
                if job.terminal
                and (job.completed_at or job.created_at) < cutoff
            ]
            for job_id in stale:
                job = self._jobs.pop(job_id, None)
                if job and job.image_path:
                    shutil.rmtree(job.image_path.parent, ignore_errors=True)

    def active_for(self, user_id: int, session_key: str) -> ScanJob | None:
        with self._lock:
            for job in self._jobs.values():
                if (
                    job.user_id == user_id
                    and job.session_key == session_key
                    and not job.terminal
                ):
                    return job
        return None

    def get_owned(
        self, job_id: str, user_id: int, session_key: str
    ) -> ScanJob | None:
        with self._lock:
            job = self._jobs.get(job_id)
        if not job or job.user_id != user_id or job.session_key != session_key:
            return None
        return job

    def start(
        self,
        user_id: int,
        session_key: str,
        device_id: str = "",
        dpi: int = 300,
    ) -> ScanJob:
        self._cleanup()
        info = ocr_engine.engine_info()
        if not info["available"]:
            raise ScanUnavailable(info["error"])

        existing = self.active_for(user_id, session_key)
        if existing:
            raise ScanBusy(existing.id, "A scan is already in progress on this workstation.")

        try:
            report = scanner_client.device_report()
        except ScannerServiceUnavailable as exc:
            raise ScanUnavailable(str(exc), getattr(exc, "diagnostics", {}) or {}) from exc
        except ScannerServiceError as exc:
            raise ScanUnavailable(str(exc), getattr(exc, "diagnostics", {}) or {}) from exc
        available = report.get("devices", [])
        diagnostics = report.get("diagnostics", {}) or {}
        if not available:
            raise ScanUnavailable(
                diagnostics.get("hint")
                or (
                    "No WIA scanner is connected. Connect the scanner, install its WIA "
                    "driver and refresh the scanner status."
                ),
                diagnostics,
            )
        selected = None
        if device_id:
            selected = next((device for device in available if device["id"] == device_id), None)
        selected = selected or available[0]

        job = ScanJob(
            user_id=user_id,
            session_key=session_key,
            device_id=selected["id"],
            device_name=selected.get("name", "WIA Scanner"),
        )
        settings.SCAN_WORK_DIR.mkdir(parents=True, exist_ok=True)
        work_dir = settings.SCAN_WORK_DIR / job.id
        work_dir.mkdir(parents=True, exist_ok=True)
        job.image_path = work_dir / "scan.png"

        with self._lock:
            self._jobs[job.id] = job
        thread = threading.Thread(
            target=self._run,
            args=(job, dpi),
            daemon=True,
            name=f"ocr-{job.id[:8]}",
        )
        thread.start()
        logger.info("Started scan job %s for user %s on %s", job.id, user_id, job.device_name)
        return job

    def start_capture(
        self,
        user_id: int,
        session_key: str,
        image_bytes: bytes,
        source_label: str = "Webcam",
        warnings: list[str] | None = None,
        qr_result: dict | None = None,
        qr_enabled: bool = False,
        document_quad=None,
    ) -> ScanJob:
        """Create a job from a validated webcam still (no hardware access here)."""
        self._cleanup()
        info = ocr_engine.engine_info()
        if not info["available"]:
            raise ScanUnavailable(info["error"])

        existing = self.active_for(user_id, session_key)
        if existing:
            raise ScanBusy(existing.id, "A capture is already being processed on this workstation.")

        job = ScanJob(
            user_id=user_id,
            session_key=session_key,
            device_id="webcam",
            device_name=(source_label or "Webcam")[:80],
        )
        settings.SCAN_WORK_DIR.mkdir(parents=True, exist_ok=True)
        work_dir = settings.SCAN_WORK_DIR / job.id
        work_dir.mkdir(parents=True, exist_ok=True)
        job.image_path = work_dir / "capture.png"
        job.image_path.write_bytes(image_bytes)

        with self._lock:
            self._jobs[job.id] = job
        thread = threading.Thread(
            target=self._run_capture,
            args=(job, list(warnings or []), qr_result, qr_enabled, document_quad),
            daemon=True,
            name=f"capture-ocr-{job.id[:8]}",
        )
        thread.start()
        logger.info("Started webcam capture job %s for user %s", job.id, user_id)
        return job

    def _set(self, job: ScanJob, status: str, stage: str, progress: int, message: str):
        with job.lock:
            job.status = status
            job.stage = stage
            job.progress = max(0, min(100, progress))
            job.message = message

    def _finish(self, job: ScanJob, status: str, message: str, error: str = "", code: str = ""):
        with job.lock:
            job.status = status
            job.stage = status
            job.progress = 100
            job.completed_at = time.time()
            job.message = message
            job.error = error
            job.error_code = code
        if status != "COMPLETED" and job.image_path:
            shutil.rmtree(job.image_path.parent, ignore_errors=True)

    def _run(self, job: ScanJob, dpi: int):
        try:
            if job.cancel_event.is_set():
                self._finish(job, "CANCELLED", "Scan cancelled.", "Scan cancelled by the operator.")
                return

            self._set(job, "CONNECTING", "CONNECTING", 6, "Connecting to the physical scanner")
            try:
                scanner_job = scanner_client.start_scan(job.device_id, dpi)
            except ScannerServiceError as exc:
                if exc.code == "BUSY":
                    raise ScanBusy("", str(exc)) from exc
                raise
            job.scanner_job_id = str(scanner_job.get("scan_id", ""))
            self._set(job, "SCANNING", "SCANNING", 15, "Scanner is acquiring the document")

            deadline = time.monotonic() + settings.SCANNER_SCAN_TIMEOUT + 30
            consecutive_errors = 0
            scan_payload = None
            while time.monotonic() < deadline:
                if job.cancel_event.is_set():
                    self._cancel_scanner(job)
                    self._finish(
                        job, "CANCELLED", "Scan cancelled.",
                        "Scan cancelled by the operator.",
                    )
                    return
                try:
                    scan_payload = scanner_client.scan_status(job.scanner_job_id)
                    consecutive_errors = 0
                except ScannerServiceUnavailable as exc:
                    consecutive_errors += 1
                    if consecutive_errors >= 4:
                        raise
                    time.sleep(0.7)
                    continue
                status = scan_payload.get("status", "SCANNING")
                if status == "SCANNING":
                    self._set(
                        job, "SCANNING", "SCANNING", 20,
                        f"Scanner is acquiring the document ({job.device_name})",
                    )
                elif status in {"QUEUED", "CANCELLING"}:
                    self._set(job, status, status, 12, "Waiting for the scanner")
                elif status == "COMPLETED":
                    break
                elif status == "CANCELLED":
                    self._finish(job, "CANCELLED", "Scan cancelled.", "Scan cancelled by the operator.")
                    return
                elif status == "FAILED":
                    raise ScannerServiceError(
                        scan_payload.get("error") or "The scanner failed to acquire the document.",
                        "SCAN_FAILED",
                    )
                time.sleep(0.6)
            else:
                self._cancel_scanner(job)
                raise ScannerServiceError(
                    "The scanner did not complete the scan in time.",
                    "SCAN_TIMEOUT",
                )

            if job.cancel_event.is_set():
                self._finish(job, "CANCELLED", "Scan cancelled.", "Scan cancelled by the operator.")
                return
            if not scan_payload or not scan_payload.get("image_base64"):
                raise ScannerServiceError(
                    "The scanner returned no image data.",
                    "SCAN_FAILED",
                )

            self._set(job, "FETCHING", "FETCHING", 48, "Receiving the scanned image")
            try:
                image_bytes = base64.b64decode(scan_payload["image_base64"], validate=True)
            except (ValueError, TypeError) as exc:
                raise ScannerServiceError("The scanner image data is invalid.", "SCAN_FAILED") from exc
            if not image_bytes:
                raise ScannerServiceError("The scanner returned an empty image.", "SCAN_FAILED")
            if len(image_bytes) > settings.SCANNER_MAX_IMAGE_BYTES:
                raise ScannerServiceError(
                    "The scanned image is too large. Use a lower scanner resolution.",
                    "IMAGE_TOO_LARGE",
                )
            job.image_path.write_bytes(image_bytes)

            def progress(stage: str, percent: int, message: str):
                mapped = {
                    "PREPROCESSING": max(55, min(percent, 68)),
                    "OCR": max(69, min(percent, 88)),
                    "EXTRACTING": max(89, min(percent, 97)),
                }.get(stage, percent)
                self._set(job, stage, stage, mapped, message)

            ocr_result = ocr.process_document(str(job.image_path), progress=progress)
            if job.cancel_event.is_set():
                self._finish(job, "CANCELLED", "Scan cancelled.", "Scan cancelled by the operator.")
                return
            with job.lock:
                job.result = ocr_result
            self._finish(job, "COMPLETED", ocr_result["message"])
            logger.info(
                "OCR job %s completed: status=%s confidence=%.1f",
                job.id,
                ocr_result["ocr_status"],
                ocr_result["confidence"],
            )
        except ScanBusy as exc:
            self._finish(job, "FAILED", "Scanner busy.", str(exc), "BUSY")
        except ocr_engine.OCRUnavailable as exc:
            self._finish(job, "FAILED", "OCR engine unavailable.", str(exc), "OCR_UNAVAILABLE")
        except ScannerServiceUnavailable as exc:
            self._finish(job, "FAILED", "Scanner service unavailable.", str(exc), exc.code)
        except ScannerServiceError as exc:
            self._finish(job, "FAILED", "Scanner error.", str(exc), exc.code)
        except Exception as exc:
            logger.exception("Scan job %s failed", job.id)
            self._finish(
                job,
                "FAILED",
                "Processing failed.",
                f"Unexpected processing error: {exc}",
                "INTERNAL",
            )

    def _run_capture(
        self,
        job: ScanJob,
        capture_warnings: list[str],
        qr_result: dict | None = None,
        qr_enabled: bool = False,
        document_quad=None,
    ):
        try:
            if job.cancel_event.is_set():
                self._finish(job, "CANCELLED", "Capture cancelled.", "Capture cancelled by the operator.")
                return

            if qr_enabled:
                self._set(job, "QR", "QR", 14, "Checking for a supported QR code")
            if qr_enabled and (
                not qr_result
                or qr_result.get("status") not in {"DECODED", "UNSUPPORTED_FORMAT"}
            ):
                try:
                    qr_result = qr.decode_image(job.image_path.read_bytes())
                except Exception:
                    # QR is an optional source; OCR remains the recovery path.
                    logger.debug("QR decoding failed; continuing with OCR", exc_info=True)
                    qr_result = {
                        "status": "NOT_FOUND",
                        "format": "",
                        "fields": {},
                        "warnings": ["QR scan was unavailable; OCR was used instead."],
                    }

            def progress(stage: str, percent: int, message: str):
                mapped = {
                    "PREPROCESSING": max(20, min(percent, 50)),
                    "OCR": max(55, min(percent, 86)),
                    "EXTRACTING": max(88, min(percent, 97)),
                }.get(stage, percent)
                self._set(job, stage, stage, mapped, message)

            ocr_result = ocr.process_document(
                str(job.image_path), progress=progress, quad=document_quad
            )
            if job.cancel_event.is_set():
                self._finish(job, "CANCELLED", "Capture cancelled.", "Capture cancelled by the operator.")
                return

            fields, conflicts = qr.combine_fields(qr_result, ocr_result)
            ocr_result["fields"] = fields
            combined_warnings = list(capture_warnings)
            combined_warnings.extend(ocr_result.get("warnings", []))
            combined_warnings.extend((qr_result or {}).get("warnings", []))
            if conflicts:
                combined_warnings.append(
                    "QR and OCR disagree on one or more fields. Review the conflict details "
                    "before entering the values."
                )
            # Preserve order while removing duplicates. Payload values are never logged.
            ocr_result["warnings"] = list(dict.fromkeys(combined_warnings))
            ocr_result["qr"] = qr_result
            ocr_result["conflicts"] = conflicts

            with job.lock:
                job.result = ocr_result
                job.qr_result = qr_result
            self._finish(job, "COMPLETED", ocr_result["message"])
            logger.info(
                "Webcam scan job %s completed: OCR=%s QR=%s confidence=%.1f",
                job.id,
                ocr_result["ocr_status"],
                (qr_result or {}).get("status", "NOT_RUN"),
                ocr_result["confidence"],
            )
        except ocr_engine.OCRUnavailable as exc:
            self._finish(job, "FAILED", "OCR engine unavailable.", str(exc), "OCR_UNAVAILABLE")
        except Exception as exc:
            logger.exception("Webcam capture job %s failed", job.id)
            self._finish(
                job,
                "FAILED",
                "Capture processing failed.",
                f"Unexpected processing error: {exc}",
                "INTERNAL",
            )

    def _cancel_scanner(self, job: ScanJob):
        if not job.scanner_job_id:
            return
        try:
            scanner_client.cancel_scan(job.scanner_job_id)
        except Exception:
            logger.warning("Could not cancel scanner job %s", job.scanner_job_id, exc_info=True)

    def cancel(self, job: ScanJob) -> ScanJob:
        if job.terminal:
            return job
        job.cancel_event.set()
        with job.lock:
            job.status = "CANCELLING"
            job.stage = "CANCELLING"
            job.message = "Cancelling scan"
        self._cancel_scanner(job)
        return job

    def release(self, job: ScanJob):
        with self._lock:
            self._jobs.pop(job.id, None)
        if job.image_path:
            shutil.rmtree(job.image_path.parent, ignore_errors=True)


_store: ScanJobStore | None = None
_store_lock = threading.Lock()


def get_store() -> ScanJobStore:
    global _store
    if _store is None:
        with _store_lock:
            if _store is None:
                _store = ScanJobStore()
    return _store
