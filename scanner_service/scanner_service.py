"""Authenticated localhost bridge between Django and a Windows WIA scanner.

Run on the gate computer:

    python scanner_service/scanner_service.py

The service binds to 127.0.0.1 by default, requires the shared bearer token from
``instance/scanner.token``, and performs real WIA acquisition via PowerShell COM.
It never returns a simulated image or OCR result.
"""
from __future__ import annotations

import base64
import copy
import hmac
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from logging.handlers import RotatingFileHandler
from pathlib import Path

from PIL import Image, ImageOps

import config

Image.MAX_IMAGE_PIXELS = 60_000_000

SERVICE_NAME = "millgate-wia-bridge"
SERVICE_VERSION = "1.0.0"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
JOB_ID_RE = re.compile(r"^[a-f0-9]{32}$")

logger = logging.getLogger("scanner_service")


class ScannerServiceError(RuntimeError):
    def __init__(self, message: str, code: str = "SCAN_FAILED", diagnostics: dict | None = None):
        super().__init__(message)
        self.code = code
        self.diagnostics = diagnostics or {}


class Job:
    def __init__(self, device_id: str, device_name: str, dpi: int, powershell: str = ""):
        self.id = uuid.uuid4().hex
        self.device_id = device_id
        self.device_name = device_name
        self.dpi = dpi
        # Use the same PowerShell bitness that enumerated the device. Some older
        # WIA drivers only expose their scanner to a 32-bit host process.
        self.powershell = powershell
        self.status = "QUEUED"
        self.created_at = time.time()
        self.started_at: float | None = None
        self.completed_at: float | None = None
        self.error = ""
        self.image_base64 = ""
        self.mime = "image/png"
        self.width = 0
        self.height = 0
        self.bytes = 0
        self.process: subprocess.Popen | None = None
        self.cancel_event = threading.Event()
        self.lock = threading.Lock()

    @property
    def terminal(self) -> bool:
        return self.status in {"COMPLETED", "FAILED", "CANCELLED"}

    def public(self, include_image: bool = True) -> dict:
        payload = {
            "scan_id": self.id,
            "status": self.status,
            "device_name": self.device_name,
            "dpi": self.dpi,
            "error": self.error,
            "created_at": datetime.fromtimestamp(self.created_at, timezone.utc).isoformat(),
            "completed_at": (
                datetime.fromtimestamp(self.completed_at, timezone.utc).isoformat()
                if self.completed_at
                else None
            ),
            "width": self.width,
            "height": self.height,
            "bytes": self.bytes,
        }
        if include_image and self.status == "COMPLETED" and self.image_base64:
            payload["image_base64"] = self.image_base64
            payload["mime"] = self.mime
        return payload


_JOBS: dict[str, Job] = {}
_JOBS_LOCK = threading.Lock()
_ACTIVE_JOB_ID: str | None = None
_DEVICE_CACHE: dict = {"at": 0.0, "devices": [], "diagnostics": {}, "powershell": ""}
_DEVICE_LOCK = threading.Lock()


def _setup_logging() -> None:
    handler = RotatingFileHandler(
        config.LOG_FILE, maxBytes=2_000_000, backupCount=4, encoding="utf-8"
    )
    console = logging.StreamHandler()
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    handler.setFormatter(formatter)
    console.setFormatter(formatter)
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    logger.addHandler(console)


def _powershell_command(
    script: Path, arguments: list[str], executable: str | None = None
) -> list[str]:
    executable = executable or shutil.which("powershell.exe") or "powershell.exe"
    return [
        executable,
        "-NoProfile",
        "-NonInteractive",
        "-STA",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script),
        *arguments,
    ]


def _parse_json_output(stdout: str) -> dict:
    text = (stdout or "").strip().lstrip("\ufeff")
    if not text:
        raise ScannerServiceError("The scanner driver returned no response.", "SCAN_FAILED")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        for line in reversed(text.splitlines()):
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                try:
                    return json.loads(line)
                except json.JSONDecodeError:
                    continue
    raise ScannerServiceError(
        "The scanner driver returned an unreadable response.", "SCAN_FAILED"
    )


def _powershell_32bit() -> str:
    """Return the 32-bit PowerShell path on 64-bit Windows, if available."""
    if sys.maxsize <= 2**32:
        return ""
    root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    candidate = root / "SysWOW64" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return str(candidate) if candidate.exists() else ""


def _normalise_devices(payload: dict) -> list[dict]:
    devices = payload.get("devices")
    # ConvertTo-Json can emit a single object instead of a one-item array in
    # some Windows PowerShell builds; accept both shapes.
    if isinstance(devices, dict):
        devices = [devices]
    if not isinstance(devices, list):
        return []
    normalised: list[dict] = []
    for device in devices:
        if not isinstance(device, dict):
            continue
        device_id = str(device.get("id") or "").strip()
        if not device_id:
            continue
        normalised.append(
            {
                "id": device_id,
                "name": device.get("name") or device.get("description") or "WIA Scanner",
                "description": device.get("description", ""),
                "manufacturer": device.get("manufacturer", ""),
                "port": device.get("port", ""),
            }
        )
    return normalised


def _run_device_script(script: Path, executable: str, bitness: str) -> dict:
    """Run one WIA enumeration attempt and always return a structured report."""
    try:
        completed = subprocess.run(
            _powershell_command(script, [], executable=executable),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=config.DEVICE_TIMEOUT_SECONDS,
            creationflags=CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        message = "Scanner detection timed out. Check the scanner and its driver."
        return {
            "ok": False,
            "devices": [],
            "error": message,
            "diagnostics": {
                "powershell_bitness": bitness,
                "wia_error": message,
                "hint": message,
            },
        }
    except OSError as exc:
        message = f"Windows could not start {bitness} scanner detection: {exc}"
        return {
            "ok": False,
            "devices": [],
            "error": message,
            "diagnostics": {
                "powershell_bitness": bitness,
                "wia_error": message,
                "hint": message,
            },
        }

    try:
        payload = _parse_json_output(completed.stdout)
    except ScannerServiceError as exc:
        detail = (completed.stderr or completed.stdout or "").strip()
        message = str(exc)
        if detail:
            message = f"{message} {detail[:600]}"
        return {
            "ok": False,
            "devices": [],
            "error": message,
            "diagnostics": {
                "powershell_bitness": bitness,
                "wia_error": message,
                "hint": message,
            },
        }

    if not isinstance(payload, dict):
        payload = {"ok": False, "devices": [], "error": "Scanner detection returned an invalid report."}
    if isinstance(payload.get("devices"), dict):
        payload["devices"] = [payload["devices"]]
    elif not isinstance(payload.get("devices"), list):
        payload["devices"] = []
    if not isinstance(payload.get("diagnostics"), dict):
        payload["diagnostics"] = {}
    payload["diagnostics"].setdefault("powershell_bitness", bitness)
    payload.setdefault("ok", False)
    payload.setdefault("error", "")
    return payload


def get_device_report(force: bool = False) -> dict:
    """Return scanner devices plus actionable WIA/PnP diagnostics.

    The first pass uses 64-bit PowerShell. If it finds nothing, a 32-bit pass is
    attempted because some older scanner drivers only expose WIA to 32-bit host
    processes. No device is ever invented when both passes find nothing.
    """
    if os.name != "nt":
        raise ScannerServiceError(
            "Physical WIA scanning is only available on Windows.", "UNSUPPORTED"
        )
    with _DEVICE_LOCK:
        if not force and time.monotonic() - _DEVICE_CACHE["at"] < 3.0:
            return {
                "devices": copy.deepcopy(_DEVICE_CACHE["devices"]),
                "diagnostics": copy.deepcopy(_DEVICE_CACHE["diagnostics"]),
                "powershell": _DEVICE_CACHE.get("powershell", ""),
            }

        started_at = time.monotonic()
        script = config.SERVICE_DIR / "wia_devices.ps1"
        executable64 = shutil.which("powershell.exe") or "powershell.exe"
        reports: list[tuple[str, dict]] = [
            ("64-bit", _run_device_script(script, executable64, "64-bit"))
        ]
        executables = {"64-bit": executable64}
        devices = _normalise_devices(reports[0][1])

        alternate_note = ""
        if not devices:
            executable32 = _powershell_32bit()
            if executable32:
                executables["32-bit"] = executable32
                alternate = _run_device_script(script, executable32, "32-bit")
                reports.append(("32-bit", alternate))
                alternate_devices = _normalise_devices(alternate)
                if alternate_devices:
                    devices = alternate_devices
            else:
                alternate_note = "32-bit PowerShell is not available on this computer."

        chosen_label = ""
        chosen: dict | None = None
        if devices:
            for label, payload in reports:
                if _normalise_devices(payload) == devices:
                    chosen_label, chosen = label, payload
                    break
        if chosen is None:
            for label, payload in reports:
                if payload.get("ok"):
                    chosen_label, chosen = label, payload
                    break

        if chosen is None:
            errors = [
                f"{label}: {payload.get('error') or 'detection failed'}"
                for label, payload in reports
            ]
            diagnostics = {}
            for _, payload in reports:
                diagnostics.update(payload.get("diagnostics") or {})
            diagnostics["attempts"] = errors
            if alternate_note:
                diagnostics["alternate_enumeration"] = alternate_note
            message = "Windows could not enumerate WIA scanners. " + "; ".join(errors)
            logger.warning("WIA enumeration failed after %.1fs: %s", time.monotonic() - started_at, message)
            raise ScannerServiceError(message, "SCANNER_ERROR", diagnostics)

        diagnostics = dict(chosen.get("diagnostics") or {})
        diagnostics["enumeration_bitness"] = chosen_label
        if len(reports) > 1:
            diagnostics["attempts"] = [
                {
                    "bitness": label,
                    "ok": bool(payload.get("ok")),
                    "device_count": len(_normalise_devices(payload)),
                    "error": str(payload.get("error") or ""),
                }
                for label, payload in reports
            ]
        if alternate_note:
            diagnostics["alternate_enumeration"] = alternate_note
        if not devices:
            diagnostics.setdefault(
                "hint",
                "Windows WIA is running, but no scanner is visible. Power on the scanner, "
                "use a USB data cable, try another USB port, and install its WIA driver.",
            )

        device_names = [device["name"] for device in devices]
        logger.info(
            "WIA enumeration completed in %.1fs: service=%s bitness=%s scanners=%s WIA devices=%s imaging devices=%s",
            time.monotonic() - started_at,
            diagnostics.get("wia_service", "unknown"),
            chosen_label or diagnostics.get("powershell_bitness", "unknown"),
            device_names or "none",
            diagnostics.get("wia_device_count", "unknown"),
            len(diagnostics.get("imaging_devices", [])),
        )

        chosen_powershell = executables.get(chosen_label, executable64)
        _DEVICE_CACHE["devices"] = devices
        _DEVICE_CACHE["diagnostics"] = diagnostics
        _DEVICE_CACHE["powershell"] = chosen_powershell
        _DEVICE_CACHE["at"] = time.monotonic()
        return {
            "devices": list(devices),
            "diagnostics": copy.deepcopy(diagnostics),
            "powershell": chosen_powershell,
        }


def list_devices(force: bool = False) -> list[dict]:
    return get_device_report(force)["devices"]


def _kill_process(process: subprocess.Popen | None) -> None:
    if process is None:
        return
    try:
        if process.poll() is None:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                capture_output=True,
                creationflags=CREATE_NO_WINDOW,
                timeout=15,
            )
    except Exception:
        logger.debug("Could not kill scanner process", exc_info=True)
        try:
            process.kill()
        except Exception:
            pass


def _cleanup_jobs() -> None:
    now = time.time()
    with _JOBS_LOCK:
        stale = [
            job_id
            for job_id, job in _JOBS.items()
            if job.terminal and job.completed_at and now - job.completed_at > config.JOB_TTL_SECONDS
        ]
        for job_id in stale:
            _JOBS.pop(job_id, None)
        if _ACTIVE_JOB_ID and _ACTIVE_JOB_ID not in _JOBS:
            globals()["_ACTIVE_JOB_ID"] = None


def _prepare_image(source_path: Path, job: Job) -> None:
    try:
        with Image.open(source_path) as image:
            image = ImageOps.exif_transpose(image).convert("RGB")
            if image.width < 100 or image.height < 100:
                raise ScannerServiceError("The scanner returned an image that is too small.", "SCAN_FAILED")
            normalized_path = source_path.parent / "scan.png"
            image.save(normalized_path, format="PNG", optimize=False)
            job.width, job.height = image.size
    except ScannerServiceError:
        raise
    except Exception as exc:
        raise ScannerServiceError(f"The scanned image could not be read: {exc}", "SCAN_FAILED") from exc

    data = normalized_path.read_bytes()
    if len(data) > config.MAX_IMAGE_BYTES:
        raise ScannerServiceError(
            "The scanned image is too large. Use a lower scanner resolution (for example 300 DPI).",
            "IMAGE_TOO_LARGE",
        )
    job.bytes = len(data)
    job.mime = "image/png"
    job.image_base64 = base64.b64encode(data).decode("ascii")


def _run_scan(job: Job) -> None:
    work_dir = config.WORK_DIR / job.id
    work_dir.mkdir(parents=True, exist_ok=True)
    output_path = work_dir / "scan.png"
    try:
        script = config.SERVICE_DIR / "wia_scan.ps1"
        with job.lock:
            job.status = "SCANNING"
            job.started_at = time.time()
        command = _powershell_command(
            script,
            [
                "-DeviceId", job.device_id,
                "-OutputPath", str(output_path),
                "-Dpi", str(job.dpi),
            ],
            executable=job.powershell or None,
        )
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )
        job.process = process
        if job.cancel_event.is_set():
            _kill_process(process)
        try:
            stdout, stderr = process.communicate(timeout=config.SCAN_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            _kill_process(process)
            raise ScannerServiceError(
                "The scanner did not finish scanning in time. Check that the document is "
                "placed on the flatbed and try again.",
                "SCAN_TIMEOUT",
            )

        if job.cancel_event.is_set():
            with job.lock:
                job.status = "CANCELLED"
                job.error = "Scan cancelled by the operator."
                job.completed_at = time.time()
            return

        payload = _parse_json_output(stdout)
        if not payload.get("ok"):
            raise ScannerServiceError(
                payload.get("error") or (stderr or "The scanner failed to acquire an image.").strip(),
                "SCAN_FAILED",
            )
        scanned_path = Path(payload.get("path") or output_path)
        if not scanned_path.exists():
            raise ScannerServiceError("The scanner reported success but no image was saved.", "SCAN_FAILED")
        _prepare_image(scanned_path, job)
        with job.lock:
            job.status = "COMPLETED"
            job.completed_at = time.time()
            job.error = ""
        logger.info("Scan %s completed (%sx%s, %s bytes)", job.id, job.width, job.height, job.bytes)
    except ScannerServiceError as exc:
        with job.lock:
            job.status = "CANCELLED" if job.cancel_event.is_set() else "FAILED"
            job.error = "Scan cancelled by the operator." if job.cancel_event.is_set() else str(exc)
            job.completed_at = time.time()
        logger.warning("Scan %s failed: %s", job.id, job.error)
    except Exception as exc:
        with job.lock:
            job.status = "CANCELLED" if job.cancel_event.is_set() else "FAILED"
            job.error = "Scan cancelled by the operator." if job.cancel_event.is_set() else (
                f"Unexpected scanner error: {exc}"
            )
            job.completed_at = time.time()
        logger.exception("Unexpected scan failure for %s", job.id)
    finally:
        job.process = None
        shutil.rmtree(work_dir, ignore_errors=True)
        with _JOBS_LOCK:
            global _ACTIVE_JOB_ID
            if _ACTIVE_JOB_ID == job.id:
                _ACTIVE_JOB_ID = None


def start_scan(device_id: str = "", dpi: int = 300) -> Job:
    global _ACTIVE_JOB_ID
    if os.name != "nt":
        raise ScannerServiceError(
            "Physical WIA scanning is only available on Windows.", "UNSUPPORTED"
        )
    try:
        dpi = int(dpi)
    except (TypeError, ValueError):
        dpi = 300
    if dpi < 150 or dpi > 600:
        raise ScannerServiceError("Scanner DPI must be between 150 and 600.", "INVALID_REQUEST")

    _cleanup_jobs()
    with _JOBS_LOCK:
        if _ACTIVE_JOB_ID:
            active = _JOBS.get(_ACTIVE_JOB_ID)
            if active and not active.terminal:
                raise ScannerServiceError(
                    "A scan is already in progress. Wait for it to finish or cancel it.",
                    "BUSY",
                )
            _ACTIVE_JOB_ID = None

    # The Django status request has just performed an explicit detection. Reuse
    # that short-lived result so scan startup does not run the WIA driver twice.
    report = get_device_report(force=False)
    devices = report["devices"]
    if not devices:
        hint = (report.get("diagnostics") or {}).get("hint") or (
            "Connect the scanner, install its WIA driver, and try again."
        )
        raise ScannerServiceError(
            hint,
            "NO_SCANNER",
            report.get("diagnostics") or {},
        )
    selected = None
    if device_id:
        selected = next((device for device in devices if device["id"] == device_id), None)
        if selected is None:
            raise ScannerServiceError(
                "The selected scanner is not available. Refresh the scanner list.",
                "DEVICE_NOT_FOUND",
            )
    else:
        selected = devices[0]

    job = Job(selected["id"], selected["name"], dpi, report.get("powershell", ""))
    with _JOBS_LOCK:
        _JOBS[job.id] = job
        _ACTIVE_JOB_ID = job.id
    thread = threading.Thread(target=_run_scan, args=(job,), daemon=True, name=f"scan-{job.id[:8]}")
    thread.start()
    logger.info("Scan %s started on %s at %s DPI", job.id, selected["name"], dpi)
    return job


def get_job(job_id: str) -> Job:
    if not JOB_ID_RE.match(job_id or ""):
        raise ScannerServiceError("Invalid scan job id.", "NOT_FOUND")
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
    if not job:
        raise ScannerServiceError("Scan job not found or expired.", "NOT_FOUND")
    return job


def cancel_scan(job_id: str) -> Job:
    job = get_job(job_id)
    if job.terminal:
        return job
    job.cancel_event.set()
    with job.lock:
        job.status = "CANCELLING"
        job.error = "Cancellation requested."
    _kill_process(job.process)
    logger.info("Cancellation requested for scan %s", job.id)
    return job


class ScannerRequestHandler(BaseHTTPRequestHandler):
    server_version = f"{SERVICE_NAME}/{SERVICE_VERSION}"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        logger.info("%s %s", self.address_string(), fmt % args)

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        header = self.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            return False
        return hmac.compare_digest(header[7:].strip(), config.TOKEN)

    def _require_auth(self) -> bool:
        if self._authorized():
            return True
        self._send_json(401, {"ok": False, "error": "Unauthorized.", "code": "UNAUTHORIZED"})
        return False

    def _read_json_body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        if length > 1_000_000:
            raise ScannerServiceError("Request body is too large.", "INVALID_REQUEST")
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ScannerServiceError("Invalid JSON request body.", "INVALID_REQUEST") from exc

    def _handle_error(self, exc: ScannerServiceError) -> None:
        status = {
            "UNAUTHORIZED": 401,
            "NOT_FOUND": 404,
            "BUSY": 409,
            "NO_SCANNER": 503,
            "UNSUPPORTED": 503,
            "SCANNER_TIMEOUT": 504,
            "SCAN_TIMEOUT": 504,
            "INVALID_REQUEST": 400,
            "DEVICE_NOT_FOUND": 404,
        }.get(exc.code, 500)
        payload = {"ok": False, "error": str(exc), "code": exc.code}
        if exc.diagnostics:
            payload["diagnostics"] = exc.diagnostics
        self._send_json(status, payload)

    def do_GET(self):
        if not self._require_auth():
            return
        try:
            if self.path == "/health":
                with _JOBS_LOCK:
                    active = _JOBS.get(_ACTIVE_JOB_ID) if _ACTIVE_JOB_ID else None
                self._send_json(200, {
                    "ok": True,
                    "service": SERVICE_NAME,
                    "version": SERVICE_VERSION,
                    "wia_available": os.name == "nt",
                    "active_job": active.public(include_image=False) if active else None,
                })
                return
            if self.path == "/devices":
                try:
                    report = get_device_report(force=True)
                except ScannerServiceError as exc:
                    self._send_json(
                        503,
                        {
                            "ok": False,
                            "devices": [],
                            "diagnostics": exc.diagnostics,
                            "error": str(exc),
                            "code": exc.code,
                        },
                    )
                    return
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "devices": report["devices"],
                        "diagnostics": report["diagnostics"],
                        "error": "",
                    },
                )
                return
            match = re.match(r"^/scan/status/([a-f0-9]{32})$", self.path)
            if match:
                job = get_job(match.group(1))
                self._send_json(200, {"ok": True, "job": job.public(include_image=True)})
                return
            self._send_json(404, {"ok": False, "error": "Endpoint not found.", "code": "NOT_FOUND"})
        except ScannerServiceError as exc:
            self._handle_error(exc)
        except Exception as exc:
            logger.exception("Unhandled GET error")
            self._send_json(500, {"ok": False, "error": f"Internal scanner service error: {exc}", "code": "INTERNAL"})

    def do_POST(self):
        if not self._require_auth():
            return
        try:
            if self.path == "/scan/start":
                body = self._read_json_body()
                job = start_scan(
                    device_id=str(body.get("device_id", "") or ""),
                    dpi=body.get("dpi", 300),
                )
                self._send_json(202, {"ok": True, "job": job.public(include_image=False)})
                return
            match = re.match(r"^/scan/cancel/([a-f0-9]{32})$", self.path)
            if match:
                job = cancel_scan(match.group(1))
                self._send_json(200, {"ok": True, "job": job.public(include_image=False)})
                return
            self._send_json(404, {"ok": False, "error": "Endpoint not found.", "code": "NOT_FOUND"})
        except ScannerServiceError as exc:
            self._handle_error(exc)
        except Exception as exc:
            logger.exception("Unhandled POST error")
            self._send_json(500, {"ok": False, "error": f"Internal scanner service error: {exc}", "code": "INTERNAL"})


class ScannerHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main() -> int:
    _setup_logging()
    if os.name != "nt":
        logger.error("This scanner bridge requires Windows WIA. Current platform: %s", os.name)
        return 2
    config.WORK_DIR.mkdir(parents=True, exist_ok=True)
    try:
        server = ScannerHTTPServer((config.HOST, config.PORT), ScannerRequestHandler)
    except OSError as exc:
        logger.exception("Could not bind the scanner bridge to %s:%s", config.HOST, config.PORT)
        print(f"Could not start the scanner bridge on {config.HOST}:{config.PORT}: {exc}", file=sys.stderr)
        return 1
    logger.info("%s %s listening on http://%s:%s", SERVICE_NAME, SERVICE_VERSION, config.HOST, config.PORT)
    logger.info("Shared token file: %s", config.TOKEN_FILE)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("Scanner service stopping")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
