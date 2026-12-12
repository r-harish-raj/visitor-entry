from __future__ import annotations

import json
import logging
import time
import uuid
from datetime import datetime

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from .forms import OtherMillVisitorForm, OutsideVisitorForm
from .models import ScannedDocument, VisitorEntry
from .services import ocr_engine, qr
from .services.capture import (
    CaptureValidationError,
    _read_request,
    check_frame,
    decode_capture,
)
from .services.scan_jobs import get_store

FORM_TOKENS_SESSION_KEY = "entry_form_tokens"
FORM_TOKEN_MAX_AGE = 2 * 60 * 60
logger = logging.getLogger(__name__)


def _issue_form_token(request, visitor_type: str) -> str:
    tokens = request.session.get(FORM_TOKENS_SESSION_KEY, {})
    now = time.time()
    tokens = {
        token: data
        for token, data in tokens.items()
        if isinstance(data, dict) and now - data.get("created", 0) < FORM_TOKEN_MAX_AGE
    }
    token = uuid.uuid4().hex
    tokens[token] = {"type": visitor_type, "created": now}
    # Keep a bounded number of open forms (for example two operator tabs).
    if len(tokens) > 20:
        tokens = dict(sorted(tokens.items(), key=lambda item: item[1].get("created", 0))[-20:])
    request.session[FORM_TOKENS_SESSION_KEY] = tokens
    request.session.modified = True
    return token


def _consume_form_token(request, token: str, visitor_type: str) -> bool:
    tokens = request.session.get(FORM_TOKENS_SESSION_KEY, {})
    data = tokens.get(token)
    if not data:
        return False
    if data.get("type") != visitor_type:
        return False
    tokens.pop(token, None)
    request.session[FORM_TOKENS_SESSION_KEY] = tokens
    request.session.modified = True
    return True


def _session_key(request) -> str:
    if not request.session.session_key:
        request.session.save()
    return request.session.session_key or ""


def _camera_status(request) -> dict:
    """Camera detection is client-side; Django reports OCR and resume state only."""
    info = ocr_engine.engine_info()
    ocr = {
        "status": info.get("status", "SERVICE_ERROR"),
        "available": info.get("available", False),
        "version": info.get("version", ""),
        "languages": info.get("languages", []),
        "opencv_version": info.get("opencv_version", ""),
        "error": info.get("error", ""),
    }
    active = get_store().active_for(request.user.id, _session_key(request))
    return {
        "camera": {
            "mode": "browser",
            "supported": True,
            "detection": "client-side",
            "permission_required": True,
        },
        "ocr": ocr,
        "active_job": active.public(include_result=False) if active else None,
        "ready": bool(ocr["available"]),
    }


def _ocr_status(force: bool = False) -> dict:
    info = ocr_engine.engine_info(force=force)
    return {
        "ocr": {
            "status": info.get("status", "SERVICE_ERROR"),
            "available": info.get("available", False),
            "version": info.get("version", ""),
            "languages": info.get("languages", []),
            "opencv_version": info.get("opencv_version", ""),
            "error": info.get("error", ""),
        }
    }


@login_required
def dashboard(request):
    visitor_type = (request.GET.get("type") or "ALL").upper()
    if visitor_type not in {"ALL", "OUTSIDE", "OTHER_MILL"}:
        visitor_type = "ALL"

    queryset = VisitorEntry.objects.all()
    counts = {
        "total": queryset.count(),
        "outside": queryset.filter(visitor_type=VisitorEntry.VisitorType.OUTSIDE).count(),
        "other_mill": queryset.filter(visitor_type=VisitorEntry.VisitorType.OTHER_MILL).count(),
    }
    if visitor_type != "ALL":
        queryset = queryset.filter(visitor_type=visitor_type)
    paginator = Paginator(queryset.order_by("-created_at", "-id"), 20)
    page_obj = paginator.get_page(request.GET.get("page"))
    query_params = request.GET.copy()
    query_params.pop("page", None)

    return render(
        request,
        "visitors/dashboard.html",
        {
            "page_obj": page_obj,
            "counts": counts,
            "active_filter": visitor_type,
            "filter_query": query_params.urlencode(),
            "title": "Visitor dashboard",
        },
    )


def _render_entry(request, visitor_type, form_class, template, *, form=None, token=None):
    if form is None:
        form = form_class(initial={"entry_date": timezone.localdate()})
    if token is None:
        token = _issue_form_token(request, visitor_type)
    return render(
        request,
        template,
        {
            "form": form,
            "form_token": token,
            "visitor_type": visitor_type,
            "page_title": (
                "Outside visitor entry"
                if visitor_type == VisitorEntry.VisitorType.OUTSIDE
                else "Other mill visitor entry"
            ),
        },
    )


@login_required
def outside_entry(request):
    visitor_type = VisitorEntry.VisitorType.OUTSIDE
    if request.method == "POST":
        return _handle_entry_post(
            request,
            visitor_type,
            OutsideVisitorForm,
            "visitors/outside_form.html",
        )
    return _render_entry(
        request, visitor_type, OutsideVisitorForm, "visitors/outside_form.html"
    )


@login_required
def other_mill_entry(request):
    visitor_type = VisitorEntry.VisitorType.OTHER_MILL
    if request.method == "POST":
        return _handle_entry_post(
            request,
            visitor_type,
            OtherMillVisitorForm,
            "visitors/other_mill_form.html",
        )
    return _render_entry(
        request,
        visitor_type,
        OtherMillVisitorForm,
        "visitors/other_mill_form.html",
    )


def _handle_entry_post(request, visitor_type, form_class, template):
    store = get_store()
    session_key = _session_key(request)
    token_valid = _consume_form_token(
        request, request.POST.get("form_token", ""), visitor_type
    )
    form = form_class(request.POST)
    form.instance.visitor_type = visitor_type

    if not token_valid:
        form.add_error(
            None,
            "This entry form was already submitted or has expired. "
            "Review the details and press Save again, or reload the form.",
        )

    job = None
    scan_job_id = (form.data.get("scan_job_id") or "").strip()
    scan_used = bool(scan_job_id)
    if scan_job_id:
        job = store.get_owned(scan_job_id, request.user.id, session_key)
        if job and not job.terminal:
            form.add_error(
                None,
                "The scanned document is still being processed. Wait for the scan to "
                "finish or cancel it before saving.",
            )
        elif not job:
            form.add_error(
                None,
                "The scan session has expired. Scan the identity document again, or "
                "clear the scan and save the manually entered details.",
            )

    if form.errors:
        return _render_entry(
            request, visitor_type, form_class, template, form=form
        )

    if job and job.status not in {"COMPLETED", "FAILED", "CANCELLED"}:
        form.add_error(None, "The scan is not in a saveable state yet.")
        return _render_entry(request, visitor_type, form_class, template, form=form)

    if job and job.status == "COMPLETED" and job.result:
        ocr_status = job.result["ocr_status"]
    elif job and job.status == "FAILED":
        ocr_status = VisitorEntry.OCRStatus.FAILED
    else:
        ocr_status = VisitorEntry.OCRStatus.NOT_SCANNED

    entry = form.save(commit=False)
    entry.visitor_type = visitor_type
    entry.ocr_status = ocr_status
    if visitor_type == VisitorEntry.VisitorType.OUTSIDE:
        entry.mill_name = ""

    try:
        with transaction.atomic():
            entry.save()
            if job:
                document = ScannedDocument(
                    scan_id=job.id,
                    visitor=entry,
                    document_type=(
                        (job.result or {}).get("fields", {}).get("id_type")
                        or entry.id_type
                    ),
                    scan_status=(
                        ScannedDocument.ScanStatus.SUCCESS
                        if job.status == "COMPLETED"
                        else (
                            ScannedDocument.ScanStatus.CANCELLED
                            if job.status == "CANCELLED"
                            else ScannedDocument.ScanStatus.FAILED
                        )
                    ),
                    scanned_at=timezone.now(),
                )
                if (
                    job.status == "COMPLETED"
                    and settings.SCAN_IMAGE_RETENTION
                    and job.image_path
                    and job.image_path.exists()
                ):
                    try:
                        with job.image_path.open("rb") as handle:
                            from django.core.files import File

                            document.scanned_file.save(
                                f"scan_{entry.entry_id}.png", File(handle), save=False
                            )
                    except OSError:
                        # Retention is optional; do not block the visitor record.
                        pass
                document.save()
    except Exception:
        if job and not job.terminal:
            pass
        form.add_error(
            None,
            "The visitor record could not be saved. Check the database and try again.",
        )
        return _render_entry(request, visitor_type, form_class, template, form=form)

    if job:
        store.release(job)
    if scan_used and not job:
        messages.warning(
            request,
            "Visitor saved without an attached scan because the scan session had expired.",
        )
    elif job and job.status == "FAILED":
        messages.warning(
            request,
            "Visitor saved without a successful scan. Verify the manually entered details.",
        )
    elif job and job.status == "CANCELLED":
        messages.warning(request, "Visitor saved after the scan was cancelled.")

    messages.success(
        request,
        f"Visitor recorded — {entry.entry_id} · {entry.visitor_name}.",
    )
    return redirect(f"{reverse('dashboard')}?type={visitor_type}")


@login_required
@require_GET
def scanner_status(request):
    """Lightweight status used by the entry page.

    Camera enumeration happens in the browser with ``navigator.mediaDevices``;
    Django only reports OCR health and whether a capture job is still running.
    """
    payload = _camera_status(request)
    logger.info(
        "Camera capture station status: ocr=%s available=%s",
        payload["ocr"]["status"],
        payload["ocr"]["available"],
    )
    return JsonResponse({"ok": True, **payload})


@login_required
@require_GET
def ocr_status(request):
    force = request.GET.get("refresh") == "1"
    try:
        payload = _ocr_status(force=force)
    except Exception:
        logger.exception("OCR health check failed unexpectedly")
        payload = {
            "ocr": {
                "status": "SERVICE_ERROR",
                "available": False,
                "version": "",
                "languages": [],
                "opencv_version": "",
                "error": "The OCR health check failed. Review the protected application log.",
            }
        }
    return JsonResponse({"ok": True, **payload})


@login_required
@require_POST
def check_capture(request):
    """Grade one preview frame in memory. No image is stored and no OCR runs."""
    try:
        result = check_frame(request)
    except CaptureValidationError as exc:
        return JsonResponse(
            {"ok": False, "error": str(exc), "code": exc.code}, status=exc.status
        )
    return JsonResponse({"ok": True, **result})


@login_required
@require_POST
def capture_scan(request):
    """Accept a validated webcam still and start the real OCR pipeline."""
    if not (request.content_type or "").lower().startswith(
        ("application/json", "multipart/form-data")
    ):
        return JsonResponse(
            {
                "ok": False,
                "error": "Send the captured image as JSON or multipart form data.",
                "code": "UNSUPPORTED_REQUEST",
            },
            status=415,
        )

    try:
        capture = decode_capture(request)
    except CaptureValidationError as exc:
        logger.info("Webcam capture rejected: code=%s quality=%s", exc.code, exc.quality)
        return JsonResponse(
            {"ok": False, "error": str(exc), "code": exc.code, "quality": exc.quality},
            status=exc.status,
        )

    qr_result = None
    qr_enabled = False
    if (request.content_type or "").lower().startswith("application/json"):
        try:
            body = json.loads(request.body.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            body = {}
        if isinstance(body, dict):
            qr_enabled = body.get("scan_mode") == "COMBINED"
            qr_payload = body.get("qr_payload")
            if qr_enabled and isinstance(qr_payload, str) and qr_payload:
                try:
                    qr_result = qr.parse_payload(qr_payload)
                except qr.QrPayloadError as exc:
                    qr_result = {
                        "status": "INVALID",
                        "format": "UNKNOWN",
                        "fields": {},
                        "warnings": [str(exc)],
                    }

    try:
        job = get_store().start_capture(
            user_id=request.user.id,
            session_key=_session_key(request),
            image_bytes=capture.data,
            source_label=capture.source_label,
            warnings=capture.warnings,
            qr_result=qr_result,
            qr_enabled=qr_enabled,
            document_quad=capture.document_quad,
        )
    except Exception as exc:
        # ScanBusy and ScanUnavailable are both runtime errors with clear text.
        from .services.scan_jobs import ScanBusy, ScanUnavailable

        if isinstance(exc, ScanBusy):
            return JsonResponse(
                {
                    "ok": False,
                    "error": str(exc),
                    "code": "BUSY",
                    "job_id": exc.job_id,
                },
                status=409,
            )
        if isinstance(exc, ScanUnavailable):
            return JsonResponse(
                {"ok": False, "error": str(exc), "code": "OCR_UNAVAILABLE"},
                status=503,
            )
        logger.exception("Could not start webcam capture job")
        return JsonResponse(
            {
                "ok": False,
                "error": "The captured image could not be processed. Try again.",
                "code": "CAPTURE_FAILED",
            },
            status=500,
        )

    logger.info(
        "Webcam capture accepted: job=%s size=%sx%s bytes=%s warnings=%s quality=%s",
        job.id,
        capture.width,
        capture.height,
        len(capture.data),
        len(capture.warnings),
        capture.quality,
    )
    return JsonResponse(
        {
            "ok": True,
            "job": job.public(include_result=False),
            "quality": capture.quality,
        },
        status=202,
    )


@login_required
@require_POST
def qr_scan(request):
    """Validate a decoded QR payload or decode one still frame with OpenCV."""
    if not (request.content_type or "").lower().startswith("application/json"):
        return JsonResponse(
            {"ok": False, "error": "Send QR data as JSON.", "code": "INVALID_REQUEST"},
            status=415,
        )
    request_limit = int(settings.CAMERA_MAX_IMAGE_BYTES * 1.5) + 16_384
    if len(request.body) > request_limit:
        return JsonResponse(
            {"ok": False, "error": "The QR scan request is too large.", "code": "QR_PAYLOAD_TOO_LARGE"},
            status=413,
        )
    try:
        body = json.loads(request.body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JsonResponse(
            {"ok": False, "error": "The QR scan request was malformed.", "code": "INVALID_REQUEST"},
            status=400,
        )
    if not isinstance(body, dict):
        return JsonResponse(
            {"ok": False, "error": "The QR scan request was malformed.", "code": "INVALID_REQUEST"},
            status=400,
        )

    try:
        payload = body.get("payload")
        if isinstance(payload, str):
            result = qr.parse_payload(payload)
        elif isinstance(body.get("image"), str):
            raw, _mime, _label = _read_request(request)
            result = qr.decode_image(raw)
        else:
            raise qr.QrPayloadError("No QR payload or image was provided.")
    except qr.QrPayloadError as exc:
        return JsonResponse(
            {"ok": False, "error": str(exc), "code": exc.code}, status=exc.status
        )
    except CaptureValidationError as exc:
        return JsonResponse(
            {"ok": False, "error": str(exc), "code": exc.code}, status=exc.status
        )

    return JsonResponse({"ok": True, "qr": result})


@login_required
@require_POST
def start_scan(request):
    """Retired flatbed/WIA entry point; the gate now uses the browser webcam."""
    return JsonResponse(
        {
            "ok": False,
            "error": (
                "Flatbed scanner capture has been replaced by webcam capture. "
                "Press Scan ID to open the camera."
            ),
            "code": "WIA_RETIRED",
        },
        status=410,
    )


@login_required
@require_GET
def scan_status(request, job_id: str):
    job = get_store().get_owned(
        job_id, request.user.id, _session_key(request)
    )
    if not job:
        raise Http404("Scan job not found.")
    payload = job.public()
    if payload.get("has_image"):
        payload["preview_url"] = reverse("scan_image", args=[job.id])
    return JsonResponse({"ok": True, "job": payload})


@login_required
@require_POST
def cancel_scan(request, job_id: str):
    store = get_store()
    job = store.get_owned(job_id, request.user.id, _session_key(request))
    if not job:
        raise Http404("Scan job not found.")
    job = store.cancel(job)
    return JsonResponse({"ok": True, "job": job.public(include_result=False)})


@login_required
@require_GET
def scan_image(request, job_id: str):
    job = get_store().get_owned(job_id, request.user.id, _session_key(request))
    if not job or not job.image_path or not job.image_path.exists():
        raise Http404("Scanned image not found.")
    response = FileResponse(open(job.image_path, "rb"), content_type="image/png")
    response["Content-Disposition"] = f'inline; filename="scan-{job.id[:8]}.png"'
    response["Cache-Control"] = "no-store, private"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
@require_GET
def scanned_document_file(request, pk: int):
    if not request.user.is_staff:
        raise Http404("Document not found.")
    document = get_object_or_404(ScannedDocument, pk=pk)
    if not document.scanned_file:
        raise Http404("No stored image for this scan.")
    try:
        handle = document.scanned_file.open("rb")
    except (OSError, ValueError) as exc:
        raise Http404("Stored scan image is unavailable.") from exc
    response = FileResponse(handle, content_type="image/png")
    response["Content-Disposition"] = f'inline; filename="scan-{document.scan_id}.png"'
    response["Cache-Control"] = "no-store, private"
    response["X-Content-Type-Options"] = "nosniff"
    return response
