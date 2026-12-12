/* Mill Gate Visitor Control — browser webcam capture + OCR station. */
(function () {
  "use strict";

  var station = document.getElementById("scan-station");
  if (!station) return;

  var jobField = document.getElementById("id_scan_job_id");
  var urls = {
    status: station.dataset.statusUrl,
    ocr: station.dataset.ocrUrl,
    qr: station.dataset.qrUrl,
    capture: station.dataset.captureUrl,
    check: station.dataset.checkUrl,
    job: station.dataset.jobTemplate,
    cancel: station.dataset.cancelTemplate,
  };

  var el = {
    liveDot: document.getElementById("live-dot"),
    state: document.getElementById("scanner-state"),
    name: document.getElementById("scanner-name"),
    meta: document.getElementById("scanner-meta"),
    error: document.getElementById("scan-error"),
    deviceWrap: document.getElementById("device-select-wrap"),
    device: document.getElementById("device-select"),
    start: document.getElementById("scan-start"),
    qrStart: document.getElementById("scan-qr"),
    combinedStart: document.getElementById("scan-combined"),
    refresh: document.getElementById("scan-refresh"),
    cancel: document.getElementById("scan-cancel"),
    stage: document.getElementById("camera-stage"),
    frame: document.querySelector("#camera-stage .camera-frame"),
    video: document.getElementById("camera-video"),
    canvas: document.getElementById("camera-canvas"),
    still: document.getElementById("camera-still"),
    guide: document.getElementById("camera-guide"),
    qrBox: document.getElementById("camera-qr-box"),
    capture: document.getElementById("camera-capture"),
    use: document.getElementById("camera-use"),
    retake: document.getElementById("camera-retake"),
    qrRescan: document.getElementById("camera-qr-rescan"),
    close: document.getElementById("camera-close"),
    hint: document.getElementById("camera-hint"),
    report: document.getElementById("camera-report"),
    reportChip: document.getElementById("report-chip"),
    reportNote: document.getElementById("report-note"),
    progress: document.getElementById("scan-progress"),
    bar: document.getElementById("progress-bar"),
    message: document.getElementById("progress-message"),
    steps: document.getElementById("scan-steps"),
    result: document.getElementById("ocr-result"),
    chip: document.getElementById("ocr-status-chip"),
    confidenceLine: document.getElementById("confidence-line"),
    confidenceFill: document.getElementById("confidence-fill"),
    confidenceValue: document.getElementById("confidence-value"),
    warnings: document.getElementById("ocr-warnings"),
    conflicts: document.getElementById("scan-conflicts"),
    resultQrRescan: document.getElementById("qr-rescan-result"),
    apply: document.getElementById("ocr-apply"),
    preview: document.getElementById("ocr-preview"),
    clear: document.getElementById("ocr-clear"),
    textWrap: document.getElementById("ocr-text-wrap"),
    text: document.getElementById("ocr-text"),
    engineDot: document.getElementById("engine-dot"),
    engineLabel: document.getElementById("engine-label"),
    dialog: document.getElementById("scan-preview-dialog"),
    dialogImage: document.getElementById("scan-preview-image"),
  };

  var STEP_ORDER = ["CONNECTING", "SCANNING", "FETCHING", "QR", "PREPROCESSING", "OCR", "EXTRACTING"];
  var TERMINAL = { COMPLETED: true, FAILED: true, CANCELLED: true };
  var STAGE_LABEL = {
    QUEUED: "Queued",
    FETCHING: "Sending the captured photo",
    QR: "Checking for a supported QR code",
    PREPROCESSING: "Enhancing the captured photo",
    OCR: "Reading text from the document",
    EXTRACTING: "Mapping fields",
    CANCELLING: "Cancelling capture",
  };
  var CAPTURE_HINT = "Align the document with the guide and wait for Document Ready.";
  // Keep native sensor detail for OCR. Never upscale: the canvas is only ever
  // scaled down from the real video/still size.
  var MAX_CAPTURE_EDGE = 2560;
  var CAPTURE_QUALITY = 0.95;

  // The alignment guide decides how far away the operator holds the card, so it
  // is sized in camera pixels, not as a share of the screen. Filling the frame
  // would put the card closer than a fixed-focus webcam can focus. Fine print on
  // an Aadhaar card needs about 400 px of sharp card width. A fixed-focus webcam
  // cannot give that; its target favours focus, which still reads the ID number.
  var GUIDE_SHARE = 0.78; // Guide width as a share of the visible preview.
  var GUIDE_ASPECT = 85.6 / 54; // ID-1 card.
  var CARD_PX_FIXED_FOCUS = 320;
  // A card that fills more than 40% of the frame is nearer than many autofocus
  // webcams can focus, so a 720p camera gets a smaller target.
  var CARD_PX_AUTOFOCUS = 640;
  var AUTOFOCUS_MAX_SHARE = 0.4;
  var MAX_PREVIEW_ZOOM = 3.2;

  var CHECK_INTERVAL_MS = 450;
  var CHECK_TIMEOUT_MS = 6000;
  var FOCUS_STABILIZE_MS = 1200;
  var REFOCUS_AFTER_MS = 4000;
  var REFOCUS_ATTEMPTS = 3;
  var SINGLE_SHOT_MS = 1500;
  var STILL_TIMEOUT_MS = 4000;
  var BURST_FRAMES = 6;
  var BURST_GAP_MS = 70;

  var cameraSupported = Boolean(
    navigator.mediaDevices && navigator.mediaDevices.getUserMedia
  );
  var cameraDevices = [];
  var cameraOpening = false;
  var stream = null;
  var track = null;
  var closingStream = false;
  var streamLost = false;
  var capturedImage = "";
  var capturedMeta = null;
  var lastDeviceLabel = "Webcam";
  var permissionState = "";
  var statusChecked = false;

  var monitorCanvas = document.createElement("canvas");
  var checkTimer = null;
  var monitorRun = 0; // Invalidates checks that were in flight when stopped.
  var liveStatus = "";
  var candidateStatus = "";
  var blurredSince = 0;
  var refocusCount = 0;
  var hasAutofocus = false;
  var focusModes = [];
  var controlsReported = false;
  var finePrintWidth = 0;
  var focusReport = "";
  var captureReport = "";
  var focusPoint = false;
  var previewZoom = 1;
  var captureRejected = false;
  var capturing = false;
  var qualitySummary = null;
  var scanMode = "OCR";
  var qrDetector = null;
  var qrDetectionActive = false;
  var qrDetectionBusy = false;
  var qrTimer = null;
  var qrStartedAt = 0;
  var qrPayload = "";
  var qrData = null;

  var statusTimer = null;
  var pollTimer = null;
  var currentJobId = null;
  var lastResult = null;
  var pollFailures = 0;
  var busy = false;
  var ocrReady = false;
  var ocrError = "";
  var statusInFlight = false;
  var ocrInFlight = false;
  var scanError = "";
  var notifiedJob = null;
  var terminalFailure = false;

  function csrfToken() {
    var meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute("content") : "";
  }

  function withJob(template, id) {
    return template.replace("JOBID", encodeURIComponent(id));
  }

  function requestJSON(url, options) {
    options = options || {};
    var headers = Object.assign({ Accept: "application/json" }, options.headers || {});
    var controller = typeof AbortController === "function" ? new AbortController() : null;
    var timeoutId;
    var request = fetch(url, {
      method: options.method || "GET",
      headers: headers,
      body: options.body,
      credentials: "same-origin",
      cache: "no-store",
      signal: controller ? controller.signal : undefined,
    })
      .then(function (response) {
        return response
          .json()
          .catch(function () {
            return { ok: false, error: "The server returned an unreadable response." };
          })
          .then(function (data) {
            if (!response.ok || data.ok === false) {
              var error = new Error(data.error || "The request could not be completed.");
              error.code = data.code || "";
              error.status = response.status;
              error.quality = data.quality || null;
              throw error;
            }
            return data;
          });
      });
    var timeout = new Promise(function (resolve, reject) {
      timeoutId = window.setTimeout(function () {
        if (controller) controller.abort();
        var error = new Error(options.timeoutMessage || "The request timed out. Try again.");
        error.code = options.timeoutCode || "REQUEST_TIMEOUT";
        reject(error);
      }, options.timeoutMs || 12000);
    });

    return Promise.race([request, timeout])
      .catch(function (error) {
        if (error.name === "AbortError") {
          var timeoutError = new Error(
            options.timeoutMessage || "The request timed out. Try again."
          );
          timeoutError.code = options.timeoutCode || "REQUEST_TIMEOUT";
          throw timeoutError;
        }
        if (error instanceof TypeError) {
          var networkError = new Error(
            "The gate application is not reachable. Check the network and try again."
          );
          networkError.code = "SERVICE_OFFLINE";
          throw networkError;
        }
        throw error;
      })
      .finally(function () {
        window.clearTimeout(timeoutId);
      });
  }

  function showError(message) {
    if (!message) {
      el.error.hidden = true;
      el.error.textContent = "";
      return;
    }
    el.error.textContent = message;
    el.error.hidden = false;
  }

  function setState(label, tone) {
    el.state.textContent = label;
    el.state.className = "scanner-state" + (tone ? " is-" + tone : "");
    el.liveDot.className = "live-dot" + (tone ? " is-" + tone : "");
  }

  function setHeader(name, meta) {
    el.name.textContent = name;
    el.meta.textContent = meta;
  }

  function updateError() {
    showError(scanError || ocrError);
  }

  function deviceLabel() {
    var selected = el.device.value;
    var found = null;
    cameraDevices.some(function (device) {
      if (device.deviceId === selected) {
        found = device;
        return true;
      }
      return false;
    });
    var label = found && found.label ? found.label : lastDeviceLabel;
    return label || "Webcam";
  }

  function cameraReady() {
    return Boolean(stream && el.video && el.video.videoWidth > 0);
  }

  function targetCardWidth() {
    if (!hasAutofocus) return CARD_PX_FIXED_FOCUS;
    return Math.min(CARD_PX_AUTOFOCUS, el.video.videoWidth * AUTOFOCUS_MAX_SHARE);
  }

  function layoutPreview() {
    if (!el.frame || !el.video) return;
    var width = el.video.videoWidth;
    var height = el.video.videoHeight;
    if (!width || !height) return;
    // Keep the preview proportional to the real video frame, then magnify the
    // centre. Only the view is magnified; the capture keeps the whole frame.
    el.frame.style.aspectRatio = width + " / " + height;
    previewZoom = Math.min(
      MAX_PREVIEW_ZOOM, Math.max(1, (GUIDE_SHARE * width) / targetCardWidth())
    );
    el.video.style.transform = "scale(" + previewZoom + ")";
    el.still.style.transform = "scale(" + previewZoom + ")";
    var guideHeight = Math.min(0.94, (GUIDE_SHARE * width) / GUIDE_ASPECT / height);
    el.guide.style.inset =
      ((1 - guideHeight) / 2) * 100 + "% " + ((1 - GUIDE_SHARE) / 2) * 100 + "%";
  }

  // The guide as fractions of the full camera frame.
  function guideInFrame() {
    var share = GUIDE_SHARE / previewZoom;
    var height =
      Math.min(0.94, (GUIDE_SHARE * el.video.videoWidth) / GUIDE_ASPECT / el.video.videoHeight) /
      previewZoom;
    return { x: (1 - share) / 2, y: (1 - height) / 2, width: share, height: height };
  }

  function focusGuidanceText() {
    if (hasAutofocus) {
      return "Start about 20 cm away (a hand's length), fill the guide with the document, and " +
        "hold it still while the camera focuses.";
    }
    return "This camera cannot adjust its focus, and close objects are always blurred. Start " +
      "about 40 cm away (a forearm's length), fill the guide, and do not move closer than that.";
  }

  function stopFocusMonitor() {
    monitorRun += 1;
    window.clearTimeout(checkTimer);
    checkTimer = null;
    liveStatus = "";
    candidateStatus = "";
    blurredSince = 0;
    refocusCount = 0;
    el.guide.classList.remove("is-ready");
  }

  function blurAdvice(quality) {
    if (hasAutofocus) {
      if (quality.document_detected && quality.document_width > targetCardWidth() * 1.2) {
        return "Too close. Move the card back until it fits the guide, then hold it still.";
      }
      return "The text is out of focus. Hold the card still; if it stays soft, move it slightly " +
        "farther away.";
    }
    if ((quality.document_width || 0) >= CARD_PX_FIXED_FOCUS * 0.8) {
      return "Too close for this camera to focus. Move the card slowly AWAY from the camera " +
        "until the text is sharp.";
    }
    return "The text is out of focus. Hold the card still and add light.";
  }

  function readyAdvice(quality) {
    if (!quality.document_detected || !finePrintWidth || quality.document_width >= finePrintWidth) {
      return "Text is sharp. Hold still and press Capture ID.";
    }
    return hasAutofocus
      ? "Sharp, but the card is small in the picture. Move it closer until it fills the guide, " +
        "so the small print can be read."
      : "Text is sharp. Hold still and press Capture ID. Small print may still be missed at " +
        "this distance.";
  }

  function statusView(status, quality) {
    var views = {
      READY: ["Document Ready", "ready", readyAdvice(quality)],
      SOFT: [
        "Focus Adjustment Required", "warning",
        "Almost sharp. " + (hasAutofocus
          ? "Hold still while the camera focuses."
          : "Move the card slightly farther away and hold it still."),
      ],
      BLURRY: ["Document Too Blurry", "warning", blurAdvice(quality)],
      LIGHTING: [
        "Insufficient Lighting", "warning",
        "The document is not lit well enough. Add light and avoid reflections and shadows.",
      ],
      TOO_SMALL: [
        "Focus Adjustment Required", "warning",
        "The document is too far away. Move it slowly closer until it fills the guide.",
      ],
      NOT_DETECTED: ["Document Not Detected", "warning", focusGuidanceText()],
    };
    return views[status] || views.NOT_DETECTED;
  }

  function showLiveStatus(status, quality) {
    var view = statusView(status, quality);
    if (status !== liveStatus) {
      liveStatus = status;
      setState(view[0], view[1]);
      el.guide.classList.toggle("is-ready", status === "READY");
    }
    // Keep the "QR data found" instruction visible during a combined scan.
    if (!(scanMode === "COMBINED" && qrData)) el.hint.textContent = view[2];
    var meta = el.video.videoWidth + " × " + el.video.videoHeight;
    if (quality.document_detected) meta += " · document " + quality.document_width + " px wide";
    setHeader(lastDeviceLabel, meta);
    focusReport = describeFocusQuality(status, quality);
    renderCameraReport();
  }

  /* Camera report: only what the browser, the video frame and Django measured. */

  function activeFocusMode() {
    try {
      return (track && track.getSettings && track.getSettings().focusMode) || "";
    } catch (error) {
      return "";
    }
  }

  function describeAutofocus() {
    if (!hasAutofocus) {
      if (focusModes.length) return "Not supported (" + focusModes.join(", ") + " focus only)";
      return controlsReported
        ? "Not supported (fixed focus)"
        : "Not reported by this browser; treated as fixed focus";
    }
    if (focusModes.indexOf("continuous") === -1) return "Supported (single-shot only)";
    var active = activeFocusMode();
    return active === "continuous"
      ? "Supported, continuous autofocus is on"
      : "Supported, but continuous autofocus is not on (current mode: " + (active || "unknown") + ")";
  }

  function describeFocusQuality(status, quality) {
    var label = {
      READY: "Sharp",
      SOFT: "Slightly soft",
      BLURRY: "Too blurry to read",
      LIGHTING: "Not enough light to judge",
      TOO_SMALL: "Document too far away",
      NOT_DETECTED: "No document in view",
    }[status] || "Not measured";
    if (status === "NOT_DETECTED" || quality.sharpness === undefined) return label;
    var text = label + " · sharpness " + quality.sharpness;
    if (!quality.document_detected) return text;
    text += " · card " + quality.document_width + " px wide";
    if (finePrintWidth && quality.document_width < finePrintWidth) {
      text += " (small print needs about " + finePrintWidth + ")";
    }
    return text;
  }

  function describeCapture(verdict, quality) {
    var text = verdict + " · " + capturedSize();
    if (quality && quality.sharpness !== undefined) {
      text += " · sharpness " + quality.sharpness + " · paper brightness " +
        Math.round(quality.white_level) + " of 255";
    }
    return text;
  }

  function setCaptureReport(text) {
    captureReport = text;
    renderCameraReport();
  }

  function setReportRow(id, text) {
    document.getElementById(id).textContent = text;
  }

  function renderCameraReport() {
    if (track && cameraReady()) {
      var width = el.video.videoWidth;
      var height = el.video.videoHeight;
      var limits = trackCapabilities();
      var size = width + " × " + height;
      if (limits.width && limits.width.max > width) {
        size += " (camera maximum " + limits.width.max + " × " + limits.height.max + ")";
      } else if (limits.width && limits.width.max) {
        size += " (camera maximum)";
      }
      setReportRow("report-model", lastDeviceLabel);
      setReportRow("report-resolution", size);
      setReportRow("report-autofocus", describeAutofocus());
      setReportRow("report-modes", focusModes.length ? focusModes.join(", ") : "None reported");
      el.reportChip.textContent =
        hasAutofocus ? "Autofocus"
          : focusModes.length ? "Manual focus"
          : controlsReported ? "Fixed focus" : "Focus unknown";
      el.reportChip.className = "ocr-status-chip " + (hasAutofocus ? "is-success" : "is-partial");
      el.reportNote.textContent = hasAutofocus
        ? "Distance: about 20 cm, until the card fills the guide."
        : "Distance: about 40 cm. Small print such as the name and date of birth may not be " +
          "readable with this camera; type those details from the card.";
      el.report.hidden = false;
    }
    setReportRow("report-focus", focusReport || "Not measured yet");
    setReportRow("report-capture", captureReport || "No photo captured yet");
  }

  // Autofocus webcams can settle on the background. Make one look again at the
  // document, then always hand control back to continuous autofocus.
  function restartFocus() {
    var current = track;
    var singleShot = focusModes.indexOf("single-shot") !== -1;
    var continuous = focusModes.indexOf("continuous") !== -1;
    if (!singleShot && !(continuous && focusModes.indexOf("manual") !== -1)) return;
    var request = { focusMode: singleShot ? "single-shot" : "manual" };
    if (singleShot && focusPoint) request.pointsOfInterest = [{ x: 0.5, y: 0.5 }];
    current
      .applyConstraints({ advanced: [request] })
      .then(function () { return delay(singleShot ? SINGLE_SHOT_MS : 150); })
      .catch(function () {
        /* The camera keeps its current focus mode. */
      })
      .then(function () {
        if (!continuous || track !== current) return undefined;
        return current.applyConstraints({ advanced: [{ focusMode: "continuous" }] });
      })
      .catch(function () {
        /* The report shows the mode the camera is really in. */
      })
      .then(renderCameraReport);
  }

  function refocusIfStuck(status) {
    if (status !== "BLURRY" && status !== "SOFT") {
      blurredSince = 0;
      refocusCount = 0;
      return;
    }
    if (!blurredSince) blurredSince = Date.now();
    // Stop after a few tries: constant refocusing would blur every capture.
    if (!hasAutofocus || !track || refocusCount >= REFOCUS_ATTEMPTS) return;
    if (Date.now() - blurredSince < REFOCUS_AFTER_MS) return;
    blurredSince = Date.now();
    refocusCount += 1;
    restartFocus();
  }

  function postImage(url, image, guide, extra, options) {
    return requestJSON(url, Object.assign({
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": csrfToken(),
      },
      body: JSON.stringify(Object.assign(
        { image: image, source_label: lastDeviceLabel, guide: guide }, extra || {}
      )),
    }, options || {}));
  }

  // Django grades preview frames with the detector and limits used for the real
  // capture, so "Document Ready" always means the document and not the scenery.
  function checkLiveFrame(run) {
    if (run !== monitorRun) return;
    function again() {
      if (run !== monitorRun) return;
      checkTimer = window.setTimeout(function () { checkLiveFrame(run); }, CHECK_INTERVAL_MS);
    }
    if (document.hidden || busy || capturing || !cameraReady()) {
      again();
      return;
    }
    var image;
    try {
      image = drawFrame(monitorCanvas, el.video).toDataURL("image/jpeg", 0.9);
    } catch (error) {
      again();
      return;
    }
    postImage(urls.check, image, guideInFrame(), null, {
      timeoutMs: CHECK_TIMEOUT_MS,
      timeoutMessage: "The live focus check timed out.",
    })
      .then(function (result) {
        if (run !== monitorRun || capturing) return;
        finePrintWidth = result.fine_print_width || 0;
        refocusIfStuck(result.status);
        // Two matching results in a row stop the status from flickering.
        if (result.status === liveStatus || result.status === candidateStatus) {
          showLiveStatus(result.status, result.quality || {});
        }
        candidateStatus = result.status;
      })
      .catch(function () {
        if (run !== monitorRun) return;
        // Never leave an old "ready" on screen when frames are not being checked.
        liveStatus = "";
        el.guide.classList.remove("is-ready");
        setState("Camera Connected", "warning");
        focusReport = "Live check unavailable";
        renderCameraReport();
        el.hint.textContent =
          "Live focus check unavailable. Capture when the text in the preview looks sharp.";
      })
      .then(again);
  }

  function startFocusMonitor() {
    stopFocusMonitor();
    checkLiveFrame(monitorRun);
  }

  function trackCapabilities() {
    try {
      return (track && track.getCapabilities && track.getCapabilities()) || {};
    } catch (error) {
      return {};
    }
  }

  // Ideal constraints are only a request. If the browser opened a smaller mode
  // than the camera offers, ask once more on the same track (no restart). This
  // runs before the focus request, because it replaces the track's constraints.
  function verifyResolution() {
    var limits = trackCapabilities();
    var best = Math.min(1920, (limits.width && limits.width.max) || 0);
    if (!track || best <= el.video.videoWidth) return Promise.resolve();
    return track
      .applyConstraints({
        width: { ideal: best },
        height: { ideal: best >= 1920 ? 1080 : best >= 1280 ? 720 : 480 },
      })
      .then(function () { return delay(300); })
      .catch(function () {
        /* Keep the mode the camera already delivers. */
      });
  }

  // A webcam without an adjustable lens reports no focusMode, or only "none" or
  // "manual". Treating "unknown" as fixed focus is safe: the longer working
  // distance also suits cameras that can focus.
  function configureFocus() {
    var capabilities = trackCapabilities();
    focusModes = Array.prototype.slice.call(capabilities.focusMode || []);
    focusPoint = "pointsOfInterest" in capabilities;
    // Other lens and image controls without focusMode mean the driver has no
    // focus control. No controls at all means the browser does not say.
    controlsReported = ["focusMode", "exposureMode", "whiteBalanceMode", "brightness"].some(
      function (name) { return name in capabilities; }
    );
    hasAutofocus =
      focusModes.indexOf("continuous") !== -1 || focusModes.indexOf("single-shot") !== -1;
    if (!track || focusModes.indexOf("continuous") === -1) return Promise.resolve();
    return track.applyConstraints({ advanced: [{ focusMode: "continuous" }] }).catch(function () {
      /* The camera keeps its default focus behaviour. */
    });
  }

  function stopQrDetection() {
    qrDetectionActive = false;
    qrDetectionBusy = false;
    if (qrTimer) {
      window.clearTimeout(qrTimer);
      qrTimer = null;
    }
    el.qrBox.hidden = true;
  }

  function showQrBounds(code) {
    var points = code && code.cornerPoints;
    var width = el.video.videoWidth;
    var height = el.video.videoHeight;
    if (!points || points.length < 4 || !width || !height) return;
    var xs = points.map(function (point) { return point.x; });
    var ys = points.map(function (point) { return point.y; });
    var left = Math.max(0, Math.min.apply(Math, xs));
    var top = Math.max(0, Math.min.apply(Math, ys));
    var right = Math.min(width, Math.max.apply(Math, xs));
    var bottom = Math.min(height, Math.max.apply(Math, ys));
    // Map frame coordinates into the magnified preview.
    el.qrBox.style.left = ((left / width - 0.5) * previewZoom + 0.5) * 100 + "%";
    el.qrBox.style.top = ((top / height - 0.5) * previewZoom + 0.5) * 100 + "%";
    el.qrBox.style.width = ((right - left) / width) * previewZoom * 100 + "%";
    el.qrBox.style.height = ((bottom - top) / height) * previewZoom * 100 + "%";
    el.qrBox.hidden = false;
  }

  function qrFallbackHint() {
    if (scanMode === "QR") {
      el.capture.hidden = false;
      el.hint.textContent =
        "Live QR detection is unavailable in this browser. Capture the ID image with the QR " +
        "code inside the guide; the server will try OpenCV decoding.";
      setState("QR Code Searching", "warning");
      setHeader(lastDeviceLabel, "Capture the QR code for OpenCV decoding");
    } else {
      el.hint.textContent =
        "This browser has no live QR detector. Combined Scan will check the captured image " +
        "with OpenCV and run OCR.";
      setState("QR Code Searching", "warning");
      setHeader(lastDeviceLabel, "QR will be checked in the captured image");
    }
  }

  function submitQrPayload(payload) {
    qrDetectionActive = false;
    qrDetectionBusy = false;
    qrPayload = payload;
    setState("QR Code Detected", "ready");
    setState("QR Code Decoding", "warning");
    setHeader(lastDeviceLabel, "QR Code Decoding");
    requestJSON(urls.qr, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": csrfToken(),
      },
      body: JSON.stringify({ payload: payload }),
      timeoutMs: 12000,
      timeoutCode: "QR_SCAN_FAILED",
      timeoutMessage: "QR decoding timed out. Try again or use OCR scan.",
    })
      .then(function (response) {
        qrData = response.qr || null;
        if (scanMode === "QR") {
          var state = qrData && qrData.status === "DECODED"
            ? "QR Scan Completed"
            : qrData && qrData.status === "UNSUPPORTED_FORMAT"
              ? "Unsupported QR Format"
              : "QR Data Invalid";
          setState(state, state === "QR Scan Completed" ? "ready" : "warning");
          setHeader(lastDeviceLabel, "QR code processed · verify any returned fields");
          renderQrResult(qrData);
          hideStage();
        } else {
          var combinedState = qrData && qrData.status === "DECODED"
            ? "QR Code Detected"
            : qrData && qrData.status === "UNSUPPORTED_FORMAT"
              ? "Unsupported QR Format"
              : "QR Data Invalid";
          setState(combinedState, qrData && qrData.status === "DECODED" ? "ready" : "warning");
          setHeader(lastDeviceLabel, "Capture the ID to compare QR data with OCR");
          el.hint.textContent =
            "QR data found. Capture the full identity document to compare it with OCR; " +
            "conflicting values will be shown for review.";
        }
      })
      .catch(function (error) {
        qrData = null;
        setState("QR Scan Failed", "warning");
        setHeader(lastDeviceLabel, "QR data could not be checked");
        scanError = error.message + " You can still capture the document for OCR.";
        updateError();
        if (scanMode === "QR") {
          el.qrRescan.hidden = false;
          updateButtons();
        }
      });
  }

  function scanQrFrame() {
    if (!qrDetectionActive || qrDetectionBusy || !cameraReady()) return;
    qrDetectionBusy = true;
    qrDetector
      .detect(el.video)
      .then(function (codes) {
        qrDetectionBusy = false;
        if (!qrDetectionActive) return;
        var code = (codes || []).find(function (item) {
          return item && typeof item.rawValue === "string" && item.rawValue.trim();
        });
        if (code) {
          showQrBounds(code);
          submitQrPayload(code.rawValue);
          return;
        }
        if (scanMode === "QR" && Date.now() - qrStartedAt >= 15000) {
          setState("QR Code Not Found", "warning");
          setHeader(lastDeviceLabel, "Still searching · keep the QR code inside the guide");
        }
        qrTimer = window.setTimeout(scanQrFrame, 220);
      })
      .catch(function () {
        qrDetectionBusy = false;
        stopQrDetection();
        qrDetector = null;
        qrFallbackHint();
      });
  }

  function startQrDetection() {
    qrPayload = "";
    qrData = null;
    qrStartedAt = Date.now();
    el.qrRescan.hidden = true;
    if (typeof window.BarcodeDetector !== "function") {
      qrDetector = null;
      qrFallbackHint();
      return;
    }
    try {
      qrDetector = new window.BarcodeDetector({ formats: ["qr_code"] });
    } catch (error) {
      qrDetector = null;
      qrFallbackHint();
      return;
    }
    qrDetectionActive = true;
    setState("QR Code Searching", "warning");
    setHeader(lastDeviceLabel, "QR Code Searching · hold the code inside the guide");
    el.hint.textContent =
      "Hold the QR code steady inside the guide. If no supported QR is found, capture the " +
      "full ID and use OCR.";
    scanQrFrame();
  }

  function delay(milliseconds) {
    return new Promise(function (resolve) {
      window.setTimeout(resolve, milliseconds);
    });
  }

  function loadBlobImage(blob) {
    return new Promise(function (resolve, reject) {
      var url = window.URL.createObjectURL(blob);
      var image = new window.Image();
      image.onload = function () {
        window.URL.revokeObjectURL(url);
        resolve(image);
      };
      image.onerror = function () {
        window.URL.revokeObjectURL(url);
        reject(new Error("The full-resolution still could not be decoded."));
      };
      image.src = url;
    });
  }

  // Copy a frame at its real pixel size. Only very large stills are scaled down;
  // nothing is ever enlarged and passed off as extra resolution.
  function drawFrame(canvas, source) {
    var width = source.naturalWidth || source.videoWidth || source.width;
    var height = source.naturalHeight || source.videoHeight || source.height;
    if (!width || !height) throw new Error("The camera returned an empty frame.");
    var scale = Math.min(1, MAX_CAPTURE_EDGE / Math.max(width, height));
    canvas.width = Math.max(1, Math.round(width * scale));
    canvas.height = Math.max(1, Math.round(height * scale));
    var context = canvas.getContext("2d");
    if (!context) throw new Error("The browser could not prepare the photo.");
    context.drawImage(source, 0, 0, canvas.width, canvas.height);
    return canvas;
  }

  // Edge energy inside the guide, used only to rank frames of the same scene.
  function frameDetail(canvas, guide) {
    var width = 480;
    var sourceWidth = canvas.width * guide.width;
    var sourceHeight = canvas.height * guide.height;
    var height = Math.max(2, Math.round((sourceHeight * width) / sourceWidth));
    var sample = document.createElement("canvas");
    sample.width = width;
    sample.height = height;
    var context = sample.getContext("2d", { willReadFrequently: true });
    context.drawImage(
      canvas, canvas.width * guide.x, canvas.height * guide.y, sourceWidth, sourceHeight,
      0, 0, width, height
    );
    var pixels = context.getImageData(0, 0, width, height).data;
    var total = 0;
    for (var y = 0; y < height - 1; y += 1) {
      for (var x = 0; x < width - 1; x += 1) {
        var at = (y * width + x) * 4 + 1; // Green carries most luminance detail.
        var across = pixels[at] - pixels[at + 4];
        var down = pixels[at] - pixels[at + width * 4];
        total += across * across + down * down;
      }
    }
    return total / (width * height);
  }

  // Hand shake and focus hunting differ from frame to frame, so take a short
  // burst and keep the sharpest one.
  function grabSharpestFrame(guide) {
    var best = null;
    function next(remaining) {
      var canvas = drawFrame(document.createElement("canvas"), el.video);
      var detail = frameDetail(canvas, guide);
      if (!best || detail > best.detail) {
        best = { canvas: canvas, detail: detail, source: "video frame" };
      }
      if (remaining <= 1) return best;
      return delay(BURST_GAP_MS).then(function () { return next(remaining - 1); });
    }
    return Promise.resolve(BURST_FRAMES).then(next);
  }

  // ImageCapture pauses and reconfigures the camera, so use it only when the
  // camera reports stills larger than its video, and keep the still only when
  // it shows the same view at least as sharply.
  function grabLargerStill(frame, guide) {
    if (!track || typeof window.ImageCapture !== "function") return Promise.resolve(frame);
    var capture;
    try {
      capture = new window.ImageCapture(track);
    } catch (error) {
      return Promise.resolve(frame);
    }
    var work = Promise.resolve()
      .then(function () { return capture.getPhotoCapabilities(); })
      .then(function (limits) {
        var width = limits.imageWidth && limits.imageWidth.max;
        var height = limits.imageHeight && limits.imageHeight.max;
        if (!width || !height || width <= frame.canvas.width) return null;
        return capture.takePhoto({ imageWidth: width, imageHeight: height });
      })
      .then(function (blob) { return blob && blob.size ? loadBlobImage(blob) : null; });
    var timeout = delay(STILL_TIMEOUT_MS).then(function () { return null; });
    return Promise.race([work, timeout])
      .then(function (image) {
        if (!image || image.naturalWidth <= frame.canvas.width) return frame;
        var sameView = Math.abs(
          image.naturalWidth / image.naturalHeight - frame.canvas.width / frame.canvas.height
        ) < 0.02;
        if (!sameView) return frame;
        var canvas = drawFrame(document.createElement("canvas"), image);
        var detail = frameDetail(canvas, guide);
        return detail >= frame.detail * 0.95
          ? { canvas: canvas, detail: detail, source: "full-resolution still" }
          : frame;
      })
      .catch(function () { return frame; });
  }

  function updateButtons() {
    el.start.disabled = busy || cameraOpening || capturing || !cameraSupported || !ocrReady;
    el.qrStart.disabled = busy || cameraOpening || capturing || !cameraSupported;
    el.combinedStart.disabled = busy || cameraOpening || capturing || !cameraSupported || !ocrReady;
    el.refresh.disabled = busy || cameraOpening || statusInFlight || ocrInFlight;
    el.refresh.classList.toggle("is-loading", statusInFlight || ocrInFlight);
    el.cancel.hidden = !(busy && currentJobId);
    el.device.disabled = busy || cameraOpening || capturing;
    el.clear.disabled = busy;
    el.capture.disabled = busy || cameraOpening || capturing || !cameraReady();
    el.use.disabled = busy || capturing || !capturedImage || captureRejected;
    el.retake.disabled = busy || cameraOpening || capturing;
    el.close.disabled = busy || cameraOpening || capturing;
    el.apply.disabled = busy;
    el.qrRescan.disabled = busy || cameraOpening;
    el.resultQrRescan.disabled = busy || cameraOpening;
  }

  function setBusy(value) {
    busy = value;
    updateButtons();
  }

  function setProgress(percent, message) {
    el.progress.hidden = false;
    var clamped = Math.max(0, Math.min(100, Math.round(percent || 0)));
    el.bar.style.width = clamped + "%";
    if (message) el.message.textContent = message;
  }

  function setSteps(stage, terminal) {
    var index = STEP_ORDER.indexOf(stage);
    Array.prototype.forEach.call(el.steps.querySelectorAll("li"), function (item, position) {
      item.classList.remove("is-active", "is-done");
      if (terminal === "COMPLETED") {
        item.classList.add("is-done");
      } else if (index >= 0 && position < index) {
        item.classList.add("is-done");
      } else if (index >= 0 && position === index && !terminal) {
        item.classList.add("is-active");
      }
    });
  }

  function resetProgress() {
    el.progress.hidden = true;
    el.bar.style.width = "2%";
    el.message.textContent = "Preparing camera";
    Array.prototype.forEach.call(el.steps.querySelectorAll("li"), function (item) {
      item.classList.remove("is-active", "is-done");
    });
  }

  function resetResult() {
    lastResult = null;
    el.result.hidden = true;
    el.warnings.innerHTML = "";
    el.conflicts.innerHTML = "";
    el.conflicts.hidden = true;
    el.resultQrRescan.hidden = true;
    el.text.textContent = "";
    el.textWrap.hidden = true;
    el.preview.hidden = true;
    el.preview.dataset.url = "";
    el.confidenceFill.style.width = "0%";
    el.confidenceValue.textContent = "—";
    el.confidenceLine.className = "confidence-line";
    el.chip.className = "ocr-status-chip";
    el.chip.textContent = "Not read";
  }

  /* ---------------------------------------------------------------------- */
  /* Camera lifecycle                                                        */
  /* ---------------------------------------------------------------------- */

  function stopStream() {
    stopQrDetection();
    stopFocusMonitor();
    closingStream = true;
    if (stream) {
      try {
        stream.getTracks().forEach(function (item) {
          item.stop();
        });
      } catch (error) {
        /* Tracks may already be gone. */
      }
    }
    stream = null;
    track = null;
    if (el.video) {
      try {
        el.video.pause();
      } catch (error) {
        /* Ignore pause failures. */
      }
      el.video.srcObject = null;
    }
    closingStream = false;
  }

  function hideStage() {
    stopStream();
    capturedImage = "";
    capturedMeta = null;
    el.stage.hidden = true;
    el.still.hidden = true;
    el.still.removeAttribute("src");
    el.video.hidden = false;
    el.capture.hidden = false;
    el.use.hidden = true;
    el.retake.hidden = true;
    el.qrRescan.hidden = true;
    el.hint.textContent = CAPTURE_HINT;
    updateButtons();
  }

  function showLiveStage() {
    el.stage.hidden = false;
    el.video.hidden = false;
    el.still.hidden = true;
    el.capture.hidden = false;
    el.use.hidden = true;
    el.retake.hidden = true;
    el.hint.textContent = focusGuidanceText();
    captureRejected = false;
  }

  function showCapturedStage() {
    stopFocusMonitor();
    el.stage.hidden = false;
    el.video.hidden = true;
    el.still.hidden = false;
    el.capture.hidden = true;
    el.use.hidden = false;
    el.retake.hidden = false;
    el.hint.textContent =
      "Check that all four corners and the text are sharp. Use this photo or retake it.";
  }

  function populateDevices(devices) {
    cameraDevices = devices || [];
    el.deviceWrap.hidden = cameraDevices.length < 2;
    var current = el.device.value;
    var signature = cameraDevices
      .map(function (device) {
        return device.deviceId;
      })
      .join("|");
    if (el.device.dataset.signature !== signature) {
      el.device.innerHTML = "";
      if (!cameraDevices.length) {
        var placeholder = document.createElement("option");
        placeholder.value = "";
        placeholder.textContent = "No camera detected";
        el.device.appendChild(placeholder);
      } else {
        cameraDevices.forEach(function (device, index) {
          var option = document.createElement("option");
          option.value = device.deviceId || "";
          option.textContent = device.label || "Camera " + (index + 1);
          el.device.appendChild(option);
        });
      }
      el.device.dataset.signature = signature;
    }
    if (
      current &&
      cameraDevices.some(function (device) {
        return device.deviceId === current;
      })
    ) {
      el.device.value = current;
    }
  }

  function listCameras() {
    if (!cameraSupported) return Promise.resolve([]);
    return navigator.mediaDevices
      .enumerateDevices()
      .then(function (devices) {
        var cameras = devices.filter(function (device) {
          return device.kind === "videoinput";
        });
        populateDevices(cameras);
        return cameras;
      });
  }

  function queryCameraPermission() {
    if (!navigator.permissions || !navigator.permissions.query) {
      return Promise.resolve("unknown");
    }
    return navigator.permissions
      .query({ name: "camera" })
      .then(function (status) {
        return status.state;
      })
      .catch(function () {
        return "unknown";
      });
  }

  function cameraProblem(label, tone, name, meta, message) {
    hideStage();
    setState(label, tone);
    setHeader(name, meta);
    scanError = message || "";
    updateError();
    updateButtons();
  }

  function refreshCameraListOnly() {
    listCameras().catch(function () {
      /* Silent: this only keeps the device list current. */
    });
  }

  function refreshCameraStatus(manual) {
    if (busy || cameraOpening || statusInFlight) return;
    if (!cameraSupported) {
      cameraProblem(
        "Camera Not Found",
        "offline",
        "Camera not supported",
        "Use Chrome or Edge on the gate computer",
        "This browser does not support webcam capture. Open the gate app in Chrome or Edge."
      );
      return;
    }

    statusInFlight = true;
    if (manual) {
      terminalFailure = false;
      scanError = "";
      updateError();
    }
    if (manual || !statusChecked) {
      setState("Camera Checking", "warning");
      setHeader("Checking for camera", "Browser webcam · local capture");
    }
    updateButtons();

    listCameras()
      .then(function (cameras) {
        return queryCameraPermission().then(function (permission) {
          return { cameras: cameras, permission: permission };
        });
      })
      .then(function (result) {
        statusChecked = true;
        permissionState = result.permission;

        if (stream && stream.active) {
          setState("Camera Connected", "ready");
          setHeader(deviceLabel(), "Live preview · document capture ready");
          return;
        }

        if (result.permission === "denied") {
          cameraProblem(
            "Camera Permission Required",
            "warning",
            "Camera access is blocked",
            "Allow camera access for this site, then press Check camera",
            "Camera permission is blocked in this browser. Click the camera icon in the address bar, allow access, then press Check camera."
          );
          return;
        }

        if (!result.cameras.length) {
          cameraProblem(
            "Camera Not Found",
            "offline",
            "No camera detected",
            "Connect a webcam and press Check camera",
            "No webcam is available. Connect the camera, install its driver if needed, then press Check camera."
          );
          return;
        }

        if (result.permission === "granted") {
          setState("Camera Connected", "ready");
          setHeader(
            "Camera ready",
            result.cameras.length + " camera" + (result.cameras.length === 1 ? "" : "s") +
              " available · press Scan ID"
          );
        } else {
          setState("Camera Permission Required", "warning");
          setHeader("Camera access needed", "Press Scan ID to allow camera access");
        }
        scanError = "";
        updateError();
      })
      .catch(function (error) {
        cameraProblem(
          "Camera Not Found",
          "offline",
          "Camera check failed",
          "The browser could not list camera devices",
          "The camera could not be checked: " + error.message
        );
      })
      .finally(function () {
        statusInFlight = false;
        updateButtons();
      });
  }

  function requestUserMedia(constraints) {
    return new Promise(function (resolve, reject) {
      var settled = false;
      var timer = window.setTimeout(function () {
        if (settled) return;
        settled = true;
        var error = new Error(
          "The camera did not start in time. Close other apps that use the webcam and try again."
        );
        error.name = "CameraTimeoutError";
        reject(error);
      }, 15000);

      navigator.mediaDevices.getUserMedia(constraints).then(
        function (mediaStream) {
          if (settled) {
            mediaStream.getTracks().forEach(function (item) {
              item.stop();
            });
            return;
          }
          settled = true;
          window.clearTimeout(timer);
          resolve(mediaStream);
        },
        function (error) {
          if (settled) return;
          settled = true;
          window.clearTimeout(timer);
          reject(error);
        }
      );
    });
  }

  function waitForFrame() {
    return new Promise(function (resolve, reject) {
      if (el.video.videoWidth > 0) {
        resolve();
        return;
      }
      var timer = window.setTimeout(function () {
        cleanup();
        var error = new Error(
          "The camera started but no video arrived. Check the camera connection and try again."
        );
        error.name = "CameraTimeoutError";
        reject(error);
      }, 12000);

      function ready() {
        if (el.video.videoWidth > 0) {
          cleanup();
          resolve();
        }
      }
      function cleanup() {
        window.clearTimeout(timer);
        el.video.removeEventListener("loadedmetadata", ready);
        el.video.removeEventListener("playing", ready);
        el.video.removeEventListener("resize", ready);
      }

      el.video.addEventListener("loadedmetadata", ready);
      el.video.addEventListener("playing", ready);
      el.video.addEventListener("resize", ready);
    }).then(function () {
      return new Promise(function (resolve) {
        window.setTimeout(resolve, 80);
      });
    });
  }

  function adoptStream(mediaStream) {
    stopStream();
    streamLost = false;
    stream = mediaStream;
    el.video.srcObject = mediaStream;
    track = mediaStream.getVideoTracks()[0] || null;
    if (track) {
      lastDeviceLabel = track.label || lastDeviceLabel;
      track.addEventListener("ended", cameraLost);
      if ("onmute" in track) {
        track.addEventListener("mute", function () {
          // Taking a still briefly mutes the track on some webcams.
          if (track && track.muted && !capturing) cameraLost();
        });
      }
    }
    return el.video
      .play()
      .catch(function () {
        /* Muted autoplay is normally allowed; frame checks catch real stalls. */
      })
      .then(waitForFrame);
  }

  function openCamera(mode) {
    if (cameraOpening || busy) return;
    if (!cameraSupported) {
      refreshCameraStatus(true);
      return;
    }

    terminalFailure = false;
    if (mode) scanMode = mode;
    qrPayload = "";
    qrData = null;
    scanError = "";
    updateError();
    resetResult();
    resetProgress();
    cameraOpening = true;
    capturedImage = "";
    stopStream();

    setState("Camera Checking", "warning");
    setHeader("Starting camera", "Requesting browser camera access");
    updateButtons();

    var constraints = {
      video: {
        width: { ideal: 1920 },
        height: { ideal: 1080 },
        // Ignored by browsers/cameras that do not expose focus control.
        focusMode: { ideal: "continuous" },
      },
      audio: false,
    };
    var selected = el.device.value;
    if (selected) {
      constraints.video.deviceId = { exact: selected };
    } else {
      constraints.video.facingMode = { ideal: "environment" };
    }

    requestUserMedia(constraints)
      .then(adoptStream)
      .then(function () {
        streamLost = false;
        capturedMeta = null;
        setState("Camera Connected", "ready");
        return verifyResolution().then(configureFocus);
      })
      .then(function () {
        cameraOpening = false;
        if (!stream) return undefined;
        layoutPreview();
        showLiveStage();
        focusReport = "";
        setCaptureReport("");
        var size = el.video.videoWidth + " × " + el.video.videoHeight;
        if (hasAutofocus) {
          setState("Autofocus Initializing", "warning");
          setHeader(lastDeviceLabel, size + " · focusing");
        } else {
          setHeader(
            lastDeviceLabel,
            size + (controlsReported ? " · fixed-focus camera" : " · focus control not reported")
          );
        }
        scanError = "";
        updateError();
        updateButtons();
        refreshCameraListOnly();
        // Exposure settles on every webcam; focus too where the lens can move.
        return delay(FOCUS_STABILIZE_MS).then(function () {
          // Some browsers list the focus controls only after the stream settles.
          if (stream && !focusModes.length) return configureFocus();
          return undefined;
        }).then(function () {
          if (!stream || el.stage.hidden) return;
          if (hasAutofocus) layoutPreview();
          renderCameraReport();
          if (capturing || capturedImage) return;
          if (scanMode !== "QR") startFocusMonitor();
          if (scanMode === "QR" || scanMode === "COMBINED") startQrDetection();
          updateButtons();
        });
      })
      .catch(function (error) {
        cameraOpening = false;
        handleCameraError(error);
      });
  }

  function handleCameraError(error) {
    var name = (error && error.name) || "";
    if (name === "NotAllowedError" || name === "PermissionDeniedError" || name === "SecurityError") {
      cameraProblem(
        "Camera Permission Required",
        "warning",
        "Camera access is blocked",
        "Allow camera access for this site, then press Check camera",
        "Camera permission was denied. Click the camera or lock icon in the address bar, allow camera access, then press Check camera."
      );
      return;
    }
    if (
      name === "NotFoundError" ||
      name === "DevicesNotFoundError" ||
      name === "OverconstrainedError" ||
      name === "ConstraintNotSatisfiedError"
    ) {
      cameraProblem(
        "Camera Not Found",
        "offline",
        "No camera detected",
        "Connect a webcam and press Check camera",
        "No usable camera was found. Connect the webcam, close other apps using it, then press Check camera."
      );
      return;
    }
    if (
      name === "NotReadableError" ||
      name === "TrackStartError" ||
      name === "AbortError" ||
      name === "CameraTimeoutError" ||
      name === "TypeError"
    ) {
      cameraProblem(
        "Camera Initialization Failed",
        "offline",
        "Camera could not start",
        "Check the camera connection and close other apps using it",
        name === "NotReadableError" || name === "TrackStartError"
          ? "The webcam is being used by another program or browser tab. Close it there, then " +
            "press Scan ID again."
          : error.message ||
            "The camera could not be initialized. Close other apps that use the webcam and try again."
      );
      return;
    }
    cameraProblem(
      "Camera Initialization Failed",
      "offline",
      "Camera could not start",
      "Check the camera connection and try again",
      (error && error.message) || "The camera could not be initialized. Press Check camera and try again."
    );
  }

  function cameraLost() {
    if (closingStream || streamLost) return;
    streamLost = true;
    hideStage();
    setState("Camera Not Found", "offline");
    setHeader("Camera disconnected", "Reconnect the webcam and press Check camera");
    scanError = "The camera disconnected. Reconnect it and press Check camera.";
    updateError();
    updateButtons();
  }

  /* ---------------------------------------------------------------------- */
  /* Capture                                                                 */
  /* ---------------------------------------------------------------------- */

  function capturePhoto() {
    if (busy || capturing || !cameraReady()) return;
    stopQrDetection();

    var width = el.video.videoWidth;
    var height = el.video.videoHeight;
    if (width < 480 || height < 360) {
      scanError =
        "The camera resolution is too low (" + width + " × " + height +
        "). Raise the webcam resolution and capture again.";
      setState("Capture Failed", "offline");
      setHeader(lastDeviceLabel, "Camera resolution is too low");
      updateError();
      return;
    }

    capturing = true;
    captureRejected = false;
    scanError = "";
    updateError();
    updateButtons();
    stopFocusMonitor();
    el.hint.textContent = "Capturing. Hold the document still.";

    var guide = guideInFrame();
    var run = monitorRun;
    grabSharpestFrame(guide)
      .then(function (frame) { return grabLargerStill(frame, guide); })
      .then(function (frame) {
        var image = frame.canvas.toDataURL("image/jpeg", CAPTURE_QUALITY);
        if (!image || image === "data:,") {
          throw new Error("The camera returned an empty frame.");
        }
        capturedImage = image;
        capturedMeta = {
          width: frame.canvas.width,
          height: frame.canvas.height,
          source: frame.source,
          guide: guide,
        };
      })
      .catch(function (error) {
        capturedImage = "";
        capturedMeta = null;
        scanError =
          "The browser could not capture a photo: " +
          (error && error.message ? error.message : error);
        setState("Capture Failed", "offline");
        setHeader(lastDeviceLabel, "Capture failed");
        updateError();
      })
      .then(function () {
        capturing = false;
        if (capturedImage && stream && run === monitorRun) {
          el.still.src = capturedImage;
          showCapturedStage();
          setState("Document Captured", "ready");
          setHeader(lastDeviceLabel, capturedSize());
          if (scanMode !== "QR") checkCapturedPhoto();
          setCaptureReport(describeCapture("Not graded", null));
        } else {
          capturedImage = "";
          if (stream && scanMode !== "QR") startFocusMonitor();
        }
        updateButtons();
      });
  }

  function capturedSize() {
    return capturedMeta.width + " × " + capturedMeta.height + " · " + capturedMeta.source;
  }

  function rejectCapture(code, message, quality) {
    captureRejected = true;
    // With no document, the measurements describe the background: leave them out.
    setCaptureReport(describeCapture(
      "Refused: " + captureFailureStatus(code), code === "DOCUMENT_NOT_DETECTED" ? null : quality
    ));
    setState(captureFailureStatus(code), "warning");
    setHeader(lastDeviceLabel, capturedSize() + " · not readable");
    el.hint.textContent = "This photo was not sent to OCR. Press Retake to try again.";
    scanError = message;
    updateError();
    updateButtons();
  }

  // Grade the still at once, so an unreadable photo never reaches OCR.
  function checkCapturedPhoto() {
    var image = capturedImage;
    setState("Image Quality Checking", "warning");
    postImage(urls.check, image, capturedMeta.guide, null, { timeoutMs: 15000 })
      .then(function (result) {
        if (capturedImage !== image || busy) return;
        if (result.code) {
          rejectCapture(result.code, result.message, result.quality);
          return;
        }
        setCaptureReport(
          describeCapture(result.status === "SOFT" ? "Passed, slightly soft" : "Passed", result.quality)
        );
        setState("Image Quality Passed", "ready");
        el.hint.textContent = result.status === "SOFT"
          ? "Readable, but slightly soft. Use this photo, or retake it for a better result."
          : "The text is sharp. Use this photo, or retake it.";
      })
      .catch(function () {
        // The same check runs again on submission, so the operator may go on.
        if (capturedImage === image && !busy) setState("Document Captured", "ready");
      });
  }

  function retakePhoto() {
    if (busy || capturing || !stream) return;
    capturedImage = "";
    capturedMeta = null;
    terminalFailure = false;
    el.still.removeAttribute("src");
    showLiveStage();
    layoutPreview();
    setState("Camera Connected", "ready");
    setHeader(lastDeviceLabel, el.video.videoWidth + " × " + el.video.videoHeight + " · live preview");
    scanError = "";
    updateError();
    if (scanMode !== "QR") startFocusMonitor();
    if (scanMode === "QR" || scanMode === "COMBINED") startQrDetection();
    updateButtons();
  }

  function usePhoto() {
    if (busy || !capturedImage) return;
    if (scanMode === "QR") {
      submitQrImage();
      return;
    }
    terminalFailure = false;
    scanError = "";
    updateError();
    resetResult();
    setBusy(true);
    qualitySummary = null;
    setState("Image Quality Checking", "warning");
    setHeader(lastDeviceLabel, "Checking resolution, focus and lighting");
    setProgress(10, "Checking the captured image quality");
    setSteps("FETCHING", null);
    updateButtons();

    postImage(urls.capture, capturedImage, capturedMeta.guide, {
      scan_mode: scanMode,
      qr_payload: scanMode === "COMBINED" ? qrPayload : "",
    }, {
      timeoutMs: 60000,
      timeoutCode: "CAPTURE_TIMEOUT",
      timeoutMessage:
        "The gate application did not accept the photo in time. Check the connection and try again.",
    })
      .then(function (payload) {
        var job = payload.job || {};
        if (!job.job_id) throw new Error("The gate application did not create a capture job.");
        qualitySummary = payload.quality || null;
        currentJobId = job.job_id;
        if (jobField) jobField.value = job.job_id;
        notifiedJob = null;
        setState("Image Quality Passed", "ready");
        setHeader(lastDeviceLabel, "Image quality passed · reading the document");
        hideStage();
        setProgress(job.progress || 15, job.message || "Processing the captured document");
        window.setTimeout(pollJob, 300);
      })
      .catch(function (error) {
        setBusy(false);
        terminalFailure = true;
        qualitySummary = null;
        resetProgress();
        setState(captureFailureStatus(error.code), error.code === "CAPTURE_FAILED" ? "offline" : "warning");
        setHeader(lastDeviceLabel, "The captured photo needs attention");
        scanError = error.message;
        updateError();
        showCapturedStage();
        if (error.status === 422) rejectCapture(error.code, error.message, error.quality);
        updateButtons();
      });
  }

  function submitQrImage() {
    terminalFailure = false;
    scanError = "";
    updateError();
    resetResult();
    setBusy(true);
    setState("QR Code Decoding", "warning");
    setHeader(lastDeviceLabel, "Checking the captured frame with OpenCV");
    requestJSON(urls.qr, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": csrfToken(),
      },
      body: JSON.stringify({ image: capturedImage, source_label: lastDeviceLabel }),
      timeoutMs: 20000,
      timeoutCode: "QR_SCAN_FAILED",
      timeoutMessage: "QR scanning timed out. Retake the image or use OCR scan.",
    })
      .then(function (response) {
        setBusy(false);
        qrData = response.qr || null;
        var result = qrData || {
          status: "INVALID",
          fields: {},
          warnings: ["The QR scan did not return a result."],
        };
        var state = result.status === "DECODED"
          ? "QR Scan Completed"
          : result.status === "UNSUPPORTED_FORMAT"
            ? "Unsupported QR Format"
            : result.status === "NOT_FOUND"
              ? "QR Code Not Found"
              : "QR Data Invalid";
        setState(state, result.status === "DECODED" ? "ready" : "warning");
        setHeader(lastDeviceLabel, "QR code processed · verify the returned fields");
        renderQrResult(result);
        hideStage();
      })
      .catch(function (error) {
        setBusy(false);
        setState("QR Scan Failed", "warning");
        setHeader(lastDeviceLabel, "QR scan failed");
        scanError = error.message + " Retake the image or use OCR scan.";
        updateError();
        showCapturedStage();
      });
  }

  function captureFailureStatus(code) {
    if (
      code === "CAPTURE_TOO_DARK" ||
      code === "CAPTURE_TOO_BRIGHT" ||
      code === "CAPTURE_LOW_CONTRAST" ||
      code === "CAPTURE_GLARE"
    ) {
      return "Insufficient Lighting";
    }
    if (code === "DOCUMENT_TOO_BLURRY") {
      return "Document Too Blurry";
    }
    if (code === "DOCUMENT_TOO_SMALL" || code === "DOCUMENT_NOT_DETECTED") {
      return "Document Not Detected";
    }
    return "Capture Failed";
  }

  function closeCamera() {
    if (busy) return;
    hideStage();
    terminalFailure = false;
    scanError = "";
    updateError();
    refreshCameraStatus(false);
    updateButtons();
  }

  /* ---------------------------------------------------------------------- */
  /* Job polling                                                             */
  /* ---------------------------------------------------------------------- */

  function pollJob() {
    window.clearTimeout(pollTimer);
    if (!currentJobId) return;

    requestJSON(withJob(urls.job, currentJobId))
      .then(function (payload) {
        pollFailures = 0;
        var job = payload.job || {};
        updateJob(job);
        if (TERMINAL[job.status]) {
          finishJob(job);
          return;
        }
        pollTimer = window.setTimeout(pollJob, 900);
      })
      .catch(function (error) {
        pollFailures += 1;
        if (pollFailures >= 5 || error.code === "NOT_FOUND" || error.status === 404) {
          finishJob({
            status: "FAILED",
            error:
              error.message ||
              "The capture job was lost. Capture the document again.",
            message: "Capture failed",
            progress: 100,
          });
          return;
        }
        pollTimer = window.setTimeout(pollJob, 1600);
      });
  }

  function updateJob(job) {
    var stage = job.stage || job.status || "PREPROCESSING";
    setProgress(job.progress, job.message || STAGE_LABEL[stage] || "Processing document");
    setSteps(stage, TERMINAL[job.status] ? job.status : null);
    if (job.status !== "FAILED" && job.status !== "CANCELLED") {
      scanError = "";
      updateError();
    }
    if (job.status === "CANCELLING") {
      setState("OCR Processing", "warning");
      setHeader(lastDeviceLabel, "Cancelling capture");
      return;
    }
    setState("OCR Processing", "warning");
    setHeader(lastDeviceLabel, job.message || STAGE_LABEL[stage] || "Reading the identity document");
  }

  function finishJob(job) {
    currentJobId = null;
    window.clearTimeout(pollTimer);
    setBusy(false);
    setSteps(job.stage || job.status, job.status);

    if (job.status === "COMPLETED") {
      setProgress(100, job.message || "Identity fields read");
      lastResult = job;
      renderResult(job);
      applyFields(job.fields || {});
      setState("OCR Completed", "ready");
      setHeader(lastDeviceLabel, "Capture complete · verify the fields before saving");
      scanError = "";
      updateError();
      if (jobField) jobField.value = job.job_id || jobField.value;
      notifiedJob = job.job_id || notifiedJob;
      hideStage();
    } else if (job.status === "CANCELLED") {
      setProgress(100, "Capture cancelled");
      scanError = "Capture cancelled. You can capture the document again or enter the details manually.";
      updateError();
      setState("Camera Connected", "warning");
      setHeader(lastDeviceLabel, "Capture cancelled");
      terminalFailure = true;
      hideStage();
    } else {
      setProgress(100, "Capture failed");
      scanError = job.error || "The captured photo could not be read.";
      updateError();
      setState("OCR Failed", "offline");
      setHeader(lastDeviceLabel, "The captured photo could not be processed");
      resetResult();
      if (jobField) jobField.value = job.job_id || "";
      terminalFailure = true;
      hideStage();
    }
    refreshCameraListOnly();
    updateButtons();
  }

  function adoptJob(job) {
    terminalFailure = false;
    currentJobId = job.job_id;
    if (jobField) jobField.value = job.job_id;
    setBusy(true);
    setProgress(job.progress || 10, job.message || "Resuming capture");
    setSteps(job.stage || job.status, null);
    setState("OCR Processing", "warning");
    setHeader(lastDeviceLabel, job.message || "Resuming capture");
    pollJob();
  }

  function resumeActiveJob() {
    requestJSON(urls.status, {
      timeoutMs: 16000,
      timeoutCode: "STATUS_TIMEOUT",
      timeoutMessage: "The capture status check timed out.",
    })
      .then(function (payload) {
        var active = payload.active_job;
        if (active && active.job_id && !busy && !currentJobId) adoptJob(active);
      })
      .catch(function () {
        /* The camera check reports its own errors; resume is best effort. */
      });
  }

  /* ---------------------------------------------------------------------- */
  /* Result, autofill and OCR health                                         */
  /* ---------------------------------------------------------------------- */

  function renderResult(job) {
    var status = job.ocr_status || "FAILED";
    var labels = { SUCCESS: "Fields read", PARTIAL: "Partial read", FAILED: "Not read" };
    var tones = { SUCCESS: "is-success", PARTIAL: "is-partial", FAILED: "is-failed" };
    el.chip.className = "ocr-status-chip " + (tones[status] || "");
    el.chip.textContent = labels[status] || "Scan result";
    if (job.qr && job.qr.status === "DECODED") {
      el.chip.className = "ocr-status-chip is-success";
      el.chip.textContent = status === "FAILED" ? "QR fields read" : "QR + OCR fields";
    }
    if (job.conflicts && job.conflicts.length) {
      el.chip.className = "ocr-status-chip is-partial";
      el.chip.textContent = "Conflicts to verify";
    }

    var confidence = Number(job.confidence || 0);
    var clamped = Math.max(0, Math.min(100, confidence));
    el.confidenceFill.style.width = clamped + "%";
    el.confidenceValue.textContent = confidence
      ? Math.round(confidence) + "% confidence"
      : "No score";
    el.confidenceLine.className =
      "confidence-line" +
      (status === "PARTIAL" ? " is-partial" : "") +
      (status === "FAILED" ? " is-failed" : "");

    el.warnings.innerHTML = "";
    (job.warnings || []).forEach(function (warning) {
      var item = document.createElement("li");
      item.textContent = warning;
      el.warnings.appendChild(item);
    });

    el.conflicts.innerHTML = "";
    (job.conflicts || []).forEach(function (conflict) {
      var item = document.createElement("li");
      item.textContent =
        (conflict.label || conflict.field) + ": QR says \"" + conflict.qr_value +
        "\"; OCR says \"" + conflict.ocr_value + "\". Enter the verified value manually.";
      el.conflicts.appendChild(item);
    });
    el.conflicts.hidden = !el.conflicts.childElementCount;
    el.resultQrRescan.hidden = !job.qr;

    el.text.textContent = job.raw_text || "";
    el.textWrap.hidden = !job.raw_text;

    if (job.preview_url) {
      el.preview.dataset.url = job.preview_url;
      el.preview.hidden = false;
    } else {
      el.preview.hidden = true;
      el.preview.dataset.url = "";
    }

    el.result.hidden = false;
  }

  function renderQrResult(qrResult) {
    qrResult = qrResult || {};
    var status = qrResult.status || "INVALID";
    var result = {
      fields: qrResult.fields || {},
      ocr_status: status === "DECODED" ? "PARTIAL" : "FAILED",
      confidence: 0,
      warnings: qrResult.warnings || [],
      raw_text: "",
      qr: qrResult,
      conflicts: [],
    };
    lastResult = result;
    renderResult(result);
    el.chip.textContent = {
      DECODED: "QR fields read",
      UNSUPPORTED_FORMAT: "Unsupported QR",
      NOT_FOUND: "QR not found",
      INVALID: "QR data invalid",
    }[status] || "QR scan failed";
    el.resultQrRescan.hidden = false;
    if (status === "DECODED") applyFields(result.fields);
  }

  function markField(input) {
    var group = input.closest(".field-group");
    if (!group) return;
    group.classList.add("is-autofilled");
    group.classList.remove("flash-updated");
    // Force a reflow so the highlight replays for each capture.
    void group.offsetWidth;
    group.classList.add("flash-updated");
    window.setTimeout(function () {
      group.classList.remove("flash-updated");
    }, 950);
  }

  function applyFields(fields) {
    if (!fields) return;
    var applied = 0;
    Object.keys(fields).forEach(function (key) {
      var value = fields[key];
      if (value === null || value === undefined) return;
      value = String(value).trim();
      if (!value) return;
      var input = document.querySelector('[data-scan-field="' + key + '"]');
      if (!input) return;
      var current = (input.value || "").trim();
      if (input.tagName === "SELECT") {
        var exists = Array.prototype.some.call(input.options, function (option) {
          return option.value === value;
        });
        if (!exists) return;
        // "OTHER" is the model default, not an operator decision. Allow a
        // detected document type to replace it, but never overwrite a
        // specific type the operator already chose.
        var replaceDefault =
          key === "id_type" && current === "OTHER" && value !== "OTHER";
        if (current && !replaceDefault) return;
      } else if (current) {
        return;
      }
      input.value = value;
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.dispatchEvent(new Event("change", { bubbles: true }));
      markField(input);
      applied += 1;
    });
    if (applied === 0 && lastResult && lastResult.fields) {
      var message = el.message.textContent;
      el.message.textContent =
        message +
        " · No empty fields to fill; read values were not used to overwrite your entries.";
    }
  }

  function renderOcrStatus(payload) {
    var ocr = payload.ocr || {};
    var labels = {
      READY: "OCR Ready",
      NOT_INSTALLED: "OCR Not Installed",
      CONFIGURATION_ERROR: "OCR Configuration Error",
      SERVICE_ERROR: "OCR Service Error",
    };
    ocrReady = ocr.status === "READY" && Boolean(ocr.available);
    ocrError = ocrReady ? "" : ocr.error || "OCR health check could not be completed.";
    el.engineDot.className = "engine-dot " + (ocrReady ? "is-ready" : "is-offline");
    if (ocrReady) {
      el.engineLabel.textContent =
        labels.READY +
        " · Tesseract " +
        (ocr.version || "") +
        " · OpenCV " +
        (ocr.opencv_version || "ready") +
        " · " +
        ((ocr.languages || []).join(", ") || "eng");
    } else {
      el.engineLabel.textContent = labels[ocr.status] || "Checking OCR engine";
    }
    updateButtons();
    if (!terminalFailure) updateError();
  }

  function refreshOcrStatus(manual) {
    if (ocrInFlight || busy) return;
    ocrInFlight = true;
    if (manual) el.engineLabel.textContent = "Checking OCR engine";
    updateButtons();
    var url = urls.ocr + (manual ? "?refresh=1" : "");
    requestJSON(url, {
      timeoutMs: 26000,
      timeoutCode: "OCR_SERVICE_ERROR",
      timeoutMessage: "The OCR health check timed out.",
    })
      .then(renderOcrStatus)
      .catch(function (error) {
        ocrReady = false;
        ocrError = error.message;
        el.engineDot.className = "engine-dot is-offline";
        el.engineLabel.textContent = "OCR Service Error";
        updateButtons();
        if (!terminalFailure) updateError();
      })
      .finally(function () {
        ocrInFlight = false;
        updateButtons();
      });
  }

  function cancelCapture() {
    if (!currentJobId) return;
    el.cancel.disabled = true;
    setState("OCR Processing", "warning");
    setHeader(lastDeviceLabel, "Cancelling capture");
    requestJSON(withJob(urls.cancel, currentJobId), {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": csrfToken(),
      },
      body: "{}",
    }).catch(function (error) {
      scanError = "Could not cancel the capture: " + error.message;
      updateError();
      el.cancel.disabled = false;
    });
  }

  function clearScan() {
    if (busy) return;
    terminalFailure = false;
    scanError = "";
    if (jobField) jobField.value = "";
    resetResult();
    resetProgress();
    document.querySelectorAll(".field-group.is-autofilled").forEach(function (group) {
      group.classList.remove("is-autofilled");
    });
    updateError();
    refreshCameraStatus(false);
    refreshOcrStatus(false);
  }

  function scheduleStatus() {
    window.clearInterval(statusTimer);
    statusTimer = window.setInterval(function () {
      if (document.hidden || busy) return;
      refreshOcrStatus(false);
      if (!stream && el.result.hidden && !terminalFailure) refreshCameraStatus(false);
    }, 20000);
  }

  /* ---------------------------------------------------------------------- */
  /* Wiring                                                                  */
  /* ---------------------------------------------------------------------- */

  el.start.addEventListener("click", function () {
    openCamera("OCR");
  });
  el.qrStart.addEventListener("click", function () {
    openCamera("QR");
  });
  el.combinedStart.addEventListener("click", function () {
    openCamera("COMBINED");
  });
  el.refresh.addEventListener("click", function () {
    refreshCameraStatus(true);
    refreshOcrStatus(true);
  });
  el.cancel.addEventListener("click", cancelCapture);
  el.capture.addEventListener("click", capturePhoto);
  el.retake.addEventListener("click", retakePhoto);
  el.qrRescan.addEventListener("click", function () {
    if (!stream || busy) return;
    terminalFailure = false;
    scanError = "";
    qrPayload = "";
    qrData = null;
    resetResult();
    el.qrRescan.hidden = true;
    showLiveStage();
    startQrDetection();
    updateButtons();
  });
  el.use.addEventListener("click", usePhoto);
  el.close.addEventListener("click", closeCamera);
  el.apply.addEventListener("click", function () {
    if (lastResult) applyFields(lastResult.fields || {});
  });
  el.clear.addEventListener("click", clearScan);
  el.resultQrRescan.addEventListener("click", function () {
    openCamera("QR");
  });

  el.device.addEventListener("change", function () {
    if (busy || cameraOpening) return;
    if (!el.stage.hidden) {
      openCamera();
    } else {
      refreshCameraStatus(true);
    }
  });

  el.video.addEventListener("loadedmetadata", function () {
    layoutPreview();
    updateButtons();
  });
  el.video.addEventListener("playing", function () {
    layoutPreview();
    updateButtons();
  });

  if (navigator.mediaDevices && navigator.mediaDevices.addEventListener) {
    navigator.mediaDevices.addEventListener("devicechange", function () {
      refreshCameraListOnly();
      if (!stream) refreshCameraStatus(false);
    });
  }

  el.preview.addEventListener("click", function () {
    var url = el.preview.dataset.url;
    if (!url) return;
    el.dialogImage.src = url;
    if (typeof el.dialog.showModal === "function") {
      el.dialog.showModal();
    } else {
      window.open(url, "_blank", "noopener");
    }
  });

  el.dialog.addEventListener("click", function (event) {
    if (event.target === el.dialog) el.dialog.close();
  });
  el.dialog.querySelectorAll("[data-close-preview]").forEach(function (button) {
    button.addEventListener("click", function () {
      el.dialog.close();
    });
  });
  el.dialog.addEventListener("close", function () {
    el.dialogImage.removeAttribute("src");
  });

  document.addEventListener("visibilitychange", function () {
    if (!document.hidden && !busy) {
      refreshOcrStatus(false);
      if (!stream && el.result.hidden && !terminalFailure) refreshCameraStatus(false);
    }
  });

  window.addEventListener("pagehide", stopStream);

  updateButtons();
  refreshCameraStatus(false);
  refreshOcrStatus(false);
  resumeActiveJob();
  scheduleStatus();
})();
