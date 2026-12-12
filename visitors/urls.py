from django.urls import path

from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("visitors/outside/new/", views.outside_entry, name="outside_entry"),
    path("visitors/other-mill/new/", views.other_mill_entry, name="other_mill_entry"),
    path("visitors/api/scanner/status/", views.scanner_status, name="scanner_status"),
    path("visitors/api/ocr/status/", views.ocr_status, name="ocr_status"),
    path("visitors/api/qr/scan/", views.qr_scan, name="qr_scan"),
    path("visitors/api/capture/", views.capture_scan, name="capture_scan"),
    path("visitors/api/capture/check/", views.check_capture, name="check_capture"),
    path("visitors/api/scan/start/", views.start_scan, name="start_scan"),
    path("visitors/api/scan/<str:job_id>/status/", views.scan_status, name="scan_status"),
    path("visitors/api/scan/<str:job_id>/cancel/", views.cancel_scan, name="cancel_scan"),
    path("visitors/api/scan/<str:job_id>/image/", views.scan_image, name="scan_image"),
    path(
        "visitors/documents/<int:pk>/file/",
        views.scanned_document_file,
        name="scanned_document_file",
    ),
]
