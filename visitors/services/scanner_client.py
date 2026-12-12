"""HTTP client for the localhost WIA scanner bridge."""
from __future__ import annotations

import logging
from urllib.parse import urlparse

import requests
from django.conf import settings

logger = logging.getLogger(__name__)


class ScannerServiceError(RuntimeError):
    def __init__(self, message: str, code: str = "SCAN_FAILED", diagnostics: dict | None = None):
        super().__init__(message)
        self.code = code
        self.diagnostics = diagnostics or {}


class ScannerServiceUnavailable(ScannerServiceError):
    def __init__(self, message: str, code: str = "SERVICE_OFFLINE"):
        super().__init__(message, code)


def _base_url() -> str:
    url = settings.SCANNER_SERVICE_URL
    parsed = urlparse(url)
    if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ScannerServiceError(
            "SCANNER_SERVICE_URL must point to the local scanner bridge on 127.0.0.1.",
            "CONFIGURATION",
        )
    return url


def _headers() -> dict:
    return {
        "Authorization": f"Bearer {settings.SCANNER_SERVICE_TOKEN}",
        "Accept": "application/json",
    }


def _request(method: str, path: str, *, json_body=None, timeout=None) -> dict:
    url = f"{_base_url()}{path}"
    timeout = timeout or (settings.SCANNER_STATUS_TIMEOUT, settings.SCANNER_STATUS_TIMEOUT)
    try:
        response = requests.request(
            method,
            url,
            json=json_body,
            headers=_headers(),
            timeout=timeout,
        )
    except requests.exceptions.ConnectionError as exc:
        logger.warning("Scanner bridge connection failed for %s", path)
        raise ScannerServiceUnavailable(
            "The local scanner service is not running. Start start_scanner.bat and try again."
        ) from exc
    except requests.exceptions.Timeout as exc:
        logger.warning("Scanner bridge request timed out for %s", path)
        raise ScannerServiceUnavailable(
            "Scanner detection timed out while waiting for the local WIA bridge.",
            "DETECTION_TIMEOUT",
        ) from exc
    except requests.exceptions.RequestException as exc:
        logger.warning("Scanner bridge request failed for %s: %s", path, exc)
        raise ScannerServiceUnavailable(
            f"The local scanner service could not be reached: {exc}"
        ) from exc

    try:
        payload = response.json()
    except ValueError as exc:
        raise ScannerServiceError(
            "The local scanner service returned an invalid response.", "BAD_RESPONSE"
        ) from exc
    if not response.ok or not payload.get("ok", False):
        diagnostics = payload.get("diagnostics")
        if not isinstance(diagnostics, dict):
            diagnostics = {}
        raise ScannerServiceError(
            payload.get("error") or "The scanner service reported an error.",
            payload.get("code", "SCAN_FAILED"),
            diagnostics,
        )
    return payload


def health() -> dict:
    return _request("GET", "/health", timeout=(2, settings.SCANNER_STATUS_TIMEOUT))


def device_report() -> dict:
    payload = _request(
        "GET",
        "/devices",
        timeout=(2, settings.SCANNER_DETECTION_TIMEOUT),
    )
    diagnostics = payload.get("diagnostics")
    if not isinstance(diagnostics, dict):
        diagnostics = {}
    return {
        "devices": payload.get("devices", []),
        "diagnostics": diagnostics,
    }


def devices() -> list[dict]:
    return device_report()["devices"]


def start_scan(device_id: str = "", dpi: int = 300) -> dict:
    payload = _request(
        "POST",
        "/scan/start",
        json_body={"device_id": device_id, "dpi": dpi},
        timeout=(3, settings.SCANNER_START_TIMEOUT),
    )
    return payload.get("job", {})


def scan_status(scan_id: str) -> dict:
    payload = _request(
        "GET",
        f"/scan/status/{scan_id}",
        timeout=(3, settings.SCANNER_STATUS_TIMEOUT),
    )
    return payload.get("job", {})


def cancel_scan(scan_id: str) -> dict:
    payload = _request(
        "POST",
        f"/scan/cancel/{scan_id}",
        json_body={},
        timeout=(3, 10),
    )
    return payload.get("job", {})
