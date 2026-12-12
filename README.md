# Mill Gate Visitor Management System

A single-workstation visitor register for an industrial mill gate. Gate staff capture a
visitor's government identity document with the gate computer's webcam, review the OCR
result, correct anything that is wrong, and save the entry.

Two visitor categories are supported:

- **Outside Visitor** — visitors who do not belong to another mill.
- **Other Mill Visitor** — visitors arriving from another mill (mill name required).

Both categories use the same dashboard, the same scan station, and the same
database. The gate is still operated manually; this application never opens a
barrier or turnstile.

---

## 1. Features

- One shared dashboard with **Total**, **Outside** and **Other Mill** counters and
  **All / Outside / Other Mill** filters.
- Separate entry pages for the two categories, sharing one form implementation.
- Real **browser webcam** capture through `navigator.mediaDevices.getUserMedia()`.
  No file upload, no simulated scan, and no local hardware bridge.
- Real **Tesseract OCR** with OpenCV preprocessing: rotation detection, deskew,
  denoising, contrast enhancement, and multi-variant page segmentation.
- Webcam **QR scan**, OCR scan, and combined scan. Browsers with
  `BarcodeDetector` decode QR codes live; OpenCV provides the still-image QR
  fallback.
- Automatic mapping of **name, ID type, ID number, date of birth, gender and
  address**. Missing or unreadable fields are left blank, never invented.
- Operator verification is mandatory before a record can be saved.
- Identity numbers, contact numbers and addresses are **encrypted at rest**.
- ID numbers are **masked in all listings** (`XXXX XXXX 0127`).
- Draft capture images are not retained by default. Optional retained files are
  private and only served to signed-in staff.
- Responsive industrial UI with live camera/OCR status and progress.
- CSRF protection, login-required views, and secrets kept outside the database.

---

## 2. Architecture

```
Browser (gate operator)
        |
        | getUserMedia -> <video> -> canvas capture
        | HTTP upload (Base64 PNG/JPEG), session + CSRF
        v
Django application  (millgate)
  - dashboard / entry forms
  - capture validation and scan job manager (in-process, threaded)
  - OCR pipeline (OpenCV + pytesseract)
  - encrypted models (SQLite)
```

The browser captures a still frame from the webcam and uploads it to a
login-required endpoint. Django validates, re-encodes and processes the image,
then returns the extracted fields. The legacy `scanner_service/` WIA bridge is
retained in the repository for older deployments but is not used by this flow.

### Project layout

```
manage.py
millgate/               Django project settings, URLs, WSGI/ASGI
core/                   encryption fields, secret storage, SQLite tuning
visitors/               models, forms, views, URLs, admin, tests
  services/
    capture.py          webcam upload validation and normalisation
    extraction.py       document type and field parser
    ocr.py              OCR orchestration and status mapping
    ocr_engine.py       Tesseract detection and variant selection
    preprocess.py       OpenCV image preparation
    scan_jobs.py        background capture/OCR jobs
    scanner_client.py   legacy WIA bridge client (retired from the UI)
scanner_service/        legacy localhost WIA bridge and PowerShell scripts
templates/              dashboard, entry pages, scan station, login
static/                 CSS, JS, bundled fonts
instance/               generated secrets, logs, scan work (git-ignored)
```

---

## 3. Requirements

- Windows 10/11 gate computer.
- Python **3.12 or newer** (tested on Python 3.14).
- A working **webcam** (built-in or USB) recognised by Windows.
- **Google Chrome or Microsoft Edge** on the gate computer. Camera capture
  requires a secure context; `http://127.0.0.1:8000/` qualifies.
- **Tesseract OCR 5.x** with the `eng` and `osd` language data.
- The Tesseract install directory on `PATH`, or `TESSERACT_CMD` set in `.env`.

Install Tesseract on Windows (recommended UB Mannheim build):

```powershell
winget install UB-Mannheim.TesseractOCR
```

Default path: `C:\Program Files\Tesseract-OCR\tesseract.exe`.

Install Python dependencies:

```powershell
python -m pip install -r requirements.txt
```

---

## 4. First-time setup

Open PowerShell in the project directory:

```powershell
python manage.py migrate
python manage.py createsuperuser
python manage.py collectstatic --noinput
```

`createsuperuser` creates the gate operator account. Each operator should have
their own account so actions can be attributed.

Start the application:

```powershell
start_app.bat
```

Open <http://127.0.0.1:8000/> and sign in.

The application runs under **Waitress** (a production WSGI server), not Django's
development server. Keep the window open while the gate is operating. To start
the system automatically at boot, create a Task Scheduler entry for
`start_app.bat` (run as the gate account, "Run whether user is logged on or not").
The legacy `start_scanner.bat` is not required for webcam capture.

### Configuration

The application works without a `.env` file. To override defaults, copy
`.env.example` to `.env` and edit it. The important optional values are:

| Setting | Default | Purpose |
| --- | --- | --- |
| `ALLOWED_HOSTS` | `127.0.0.1,localhost` | Keep loopback-only unless the UI is served on a LAN. |
| `CAMERA_MAX_IMAGE_BYTES` | `12582912` | Largest accepted webcam upload (12 MB). |
| `CAMERA_MIN_WIDTH` | `480` | Reject frames narrower than this. |
| `CAMERA_MIN_HEIGHT` | `360` | Reject frames shorter than this. |
| `TESSERACT_CMD` | auto-detected | Set when Tesseract is not on `PATH`. |
| `OCR_MIN_CONFIDENCE` | `45` | Below this, the result is marked partial. |
| `SCAN_IMAGE_RETENTION` | `False` | Keep capture images only if policy requires it. |

### Generated secrets

On first start, these files are created in `instance/`:

- `django.secret.key` — Django session/CSRF signing key.
- `field-encryption.key` — Fernet key for ID number, contact and address.
- `scanner.token` — only created if the legacy WIA bridge is used.

**Back up the `instance/` directory together with `db.sqlite3`.** If
`field-encryption.key` is lost, previously stored identity fields cannot be
decrypted. Never copy a database to another machine without its matching key.

---

## 5. Camera setup and health

1. Connect the webcam and confirm it appears in **Windows Settings → Bluetooth &
   devices → Cameras**. Allow Windows to install the driver.
2. Open the app in Chrome or Edge and sign in.
3. The entry page reports **Camera Checking**, then **Camera Connected** when a
   camera is available, or **Camera Permission Required** until access is
   granted. Press **Scan ID** to let the browser request access; a permission
   prompt appears the first time.
4. If access was blocked earlier, click the camera or lock icon in the address
   bar, allow camera access for `127.0.0.1:8000`, then press **Check camera**.
5. Use the camera selector on the station if the computer has more than one
   camera.

Useful checks:

- **Camera Not Found** — no camera is detected, or the device is disabled in
  Windows Device Manager.
- **Camera Initialization Failed** — the camera exists but could not start;
  close other apps that use it and try again.
- **OCR Ready** in the station header confirms Tesseract and OpenCV are healthy.
  The OCR health check is also available at
  `/visitors/api/ocr/status/?refresh=1` for signed-in staff.

The entry page reports **Camera Checking**, **Camera Connected**, **Camera Not
Found**, **Camera Permission Required**, **Camera Initialization Failed**,
**Document Captured**, **OCR Processing**, **OCR Completed** and **Capture
Failed**. **Scan ID** opens the live preview; **Capture ID** freezes the frame;
**Use this photo** sends it for OCR; **Retake** returns to the live preview.

The browser asks for a 1920×1080 stream when available and caps the uploaded
frame at 2000 px on the long edge. Very dark, overexposed, too-small or
unsupported images are rejected with a clear message instead of being sent to
OCR. The `scanner_service/` WIA bridge and `start_scanner.bat` are legacy and not
used by this workflow.

### QR scan formats

QR extraction accepts the explicit `millgate.identity.v1` JSON format only:

```json
{
  "format": "millgate.identity.v1",
  "fields": {
    "visitor_name": "<printed name>",
    "id_type": "<supported ID type>",
    "id_number": "<ID number>",
    "date_of_birth": "<YYYY-MM-DD>",
    "gender": "<supported value>",
    "address": "<printed address>"
  }
}
```

Each value is validated independently; absent or invalid values remain blank.
Unknown formats and protected identity QR codes are not decrypted or opened as
URLs. Combined scan compares QR values with OCR; conflicting values are left
blank for the operator and shown side by side for review.

---

## 6. Daily gate workflow

1. Sign in and choose **Outside Visitor** or **Other Mill Visitor**.
2. Press **Scan ID** and allow camera access if prompted.
3. Hold the identity document flat and straight inside the preview frame.
4. Press **Capture ID**, then **Use this photo**. Use **Retake** if the frame is
   blurry, glaring or incomplete.
5. The OCR result fills the matching fields. A confidence and status banner shows
   whether the read was complete, partial, or failed.
6. Check the document against the screen. Correct any field. Fields the camera
   could not read stay blank.
6. Select the ID type, enter or confirm the contact number, purpose of visit and
   person/department to meet.
7. For **Other Mill**, enter the originating mill name.
8. Tick **I have verified these details...** and save.

Entry date and time default to "now". Future entry dates are rejected.

### OCR behaviour

- Document types recognised: Aadhaar, PAN, Voter ID (EPIC), Driving Licence,
  Passport, and generic government IDs.
- Aadhaar is checksum-validated. PAN, voter, DL and passport formats are
  normalised and checked.
- Low-confidence results are marked **PARTIAL** and the operator is warned.
- Unreadable text is never turned into a guessed name, ID, date or address.
- If OCR or the camera fails, the operator can still complete the form manually
  and save the verified details.

### Image retention

By default, capture images live only in the temporary job workspace and are
deleted when the job expires. Uploads are decoded and re-encoded to PNG before
OCR, which strips camera metadata. If `SCAN_IMAGE_RETENTION=True`, the image is
attached to the saved entry as a private `ScannedDocument`; it is reachable only
through a login-required staff view, never from a public media URL.

---

## 7. Dashboard and records

The dashboard shows:

| Field | Notes |
| --- | --- |
| Entry ID | Generated, e.g. `MG-20261211-0001` |
| Name | Visitor name |
| Type | Outside / Other Mill |
| ID | Masked identity number |
| Contact | Contact number, shown to signed-in gate staff |
| Purpose | Purpose of visit |
| Entry date / time | Recorded gate entry |

Filters: **All**, **Outside**, and **Other Mill**. Records are also available in
Django admin at `/admin/` for staff with the appropriate permissions.

---

## 8. Security and privacy

- All application pages require authentication.
- Forms use Django CSRF protection and a one-time form token to prevent duplicate
  submissions.
- `id_number`, `contact_number` and `address` are encrypted with Fernet before
  storage. Listings use masked values.
- Camera uploads require a signed-in session, CSRF token, image MIME type, size
  and dimension limits. The server rejects invalid payloads before OCR.
- The legacy scanner bridge, if run, is loopback-only and authenticated with a
  shared token kept outside source control.
- Capture files, if retained, are stored under `media/private_scans/` and served
  only by an authenticated view.
- `DEBUG` is off by default. Session and CSRF cookies are `HttpOnly`/`SameSite=Lax`.
- The gate barrier is always operated manually.

For LAN access, put the application behind a TLS reverse proxy and update
`ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, and the secure-cookie settings. Browsers
only expose the webcam on secure origins, so camera capture will not work over
plain HTTP on another host.

---

## 9. Backups

Back up these items together, ideally daily:

- `db.sqlite3` (and `db.sqlite3-wal`, `db.sqlite3-shm` if present)
- the entire `instance/` directory (keys, token, logs)
- retained scan files under `media/private_scans/` if retention is enabled

Store backups encrypted. Losing the encryption key makes identity fields
unreadable; leaking the key plus the database exposes the encrypted data.

---

## 10. Testing

Run the automated suite:

```powershell
python manage.py test visitors.tests -v 2
```

Current result: **48 tests pass**. Coverage includes:

- extraction for Aadhaar, PAN and voter ID formats (driving licence and passport
  formats were additionally smoke-tested);
- missing-field behaviour (blank, never fabricated);
- model entry-ID allocation, masking and encryption;
- form validation for both visitor categories;
- authentication, dashboard counters, filters and save flows;
- webcam capture validation (PNG/JPEG, size, darkness, unsupported type) and
  retired WIA endpoint behaviour;
- an end-to-end capture → OpenCV → **real Tesseract** run against a generated
  identity card, for both entry pages.

### Verification status on this machine

- Django checks: no issues.
- Automated tests: **48 passing**.
- Real OCR: verified end-to-end with Tesseract 5.4 against a generated
  Aadhaar-style card; name, Aadhaar number, date of birth, gender and address were
  extracted correctly.
- Browser capture path: verified with headless Chrome's fake media device fed by
  the generated card. The real `getUserMedia` → `<video>` → canvas → upload →
  Django validation → OpenCV → Tesseract → autofill path completed for both
  **Outside Visitor** and **Other Mill Visitor**, filling all six fields at 95%
  confidence. Permission-denied, no-device, disconnect and camera-timeout states
  were also exercised in the browser.
- **Physical webcam: not verified here.** This machine has no usable physical
  camera, so a real optical capture with the gate webcam is unconfirmed. On the
  gate PC, allow camera access and run one real capture for each visitor type
  before going live.

---

## 11. Troubleshooting

| Symptom | Action |
| --- | --- |
| "Camera Permission Required" | Click the camera or lock icon in the address bar, allow camera access, then press **Check camera**. |
| "Camera Not Found" | Connect/power on the webcam, check Windows **Cameras** settings, then press **Check camera**. |
| "Camera Initialization Failed" | Close other apps using the webcam (Teams, Zoom, Camera), reconnect the device, and try again. |
| Previews but capture is rejected as too dark | Improve lighting; avoid pointing the camera at a bright window or lamp. |
| "Tesseract OCR is not available" | Install Tesseract, add it to `PATH`, or set `TESSERACT_CMD` in `.env`. |
| OCR is consistently partial | Fill the frame with the document, keep it flat and straight, reduce glare, and verify manually. |
| Login page loops or CSRF error | Use `http://127.0.0.1:8000/` (not a different hostname) and check `CSRF_TRUSTED_ORIGINS`. |
| Identity fields show as unreadable | The `instance/field-encryption.key` does not match the database. Restore the matching key. |
| Port 8000 already in use | Stop the other process or change the `--listen` port in `start_app.bat`. |

---

## 12. Operational limits

- The scan job store is in memory: it works with the single Waitress process used
  by `start_app.bat`. Do not run multiple application workers without moving the
  job store to a shared backend.
- This is a single-workstation design: the capture is uploaded from the browser
  on the gate computer. It is not a remote or multi-site camera service.
- Camera capture needs a browser-permitted webcam and a secure origin
  (`127.0.0.1` or HTTPS). Headless or kiosk browsers must allow camera access.
- OCR is an assistant, not an authority. The operator remains responsible for
  checking the document and verified details before saving.
