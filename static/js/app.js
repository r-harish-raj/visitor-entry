/* Mill Gate Visitor Control — shared shell behaviour. */
(function () {
  "use strict";

  // Live gate clock (the server renders the correct initial time and timezone).
  var clock = document.getElementById("gate-clock");
  var dateLine = document.getElementById("gate-date");
  if (clock) {
    var started = new Date(clock.getAttribute("datetime") || Date.now());
    var base = isNaN(started.getTime()) ? new Date() : started;
    var loadedAt = Date.now();
    var tick = function () {
      var now = new Date(base.getTime() + (Date.now() - loadedAt));
      clock.textContent = now.toLocaleTimeString("en-GB", {
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hour12: false,
      });
      if (dateLine) {
        dateLine.textContent = now.toLocaleDateString("en-GB", {
          weekday: "short",
          day: "2-digit",
          month: "short",
          year: "numeric",
        });
      }
    };
    tick();
    window.setInterval(tick, 1000);
  }

  // Mobile navigation.
  var toggle = document.getElementById("mobile-nav-toggle");
  var nav = document.getElementById("main-nav");
  if (toggle && nav) {
    toggle.addEventListener("click", function () {
      var open = nav.classList.toggle("is-open");
      toggle.setAttribute("aria-expanded", open ? "true" : "false");
      toggle.setAttribute("aria-label", open ? "Close navigation" : "Open navigation");
    });
  }

  // Dismissible flash messages.
  document.querySelectorAll("[data-dismiss-flash]").forEach(function (button) {
    button.addEventListener("click", function () {
      var flash = button.closest(".flash");
      if (!flash) return;
      flash.style.transition = "opacity 160ms ease, transform 160ms ease";
      flash.style.opacity = "0";
      flash.style.transform = "translateY(-4px)";
      window.setTimeout(function () {
        flash.remove();
      }, 180);
    });
  });

  // Keep the scan form's submit button from being double-clicked.
  var entryForm = document.getElementById("visitor-entry-form");
  if (entryForm) {
    entryForm.addEventListener("submit", function () {
      var save = document.getElementById("save-entry");
      if (save && entryForm.checkValidity && entryForm.checkValidity()) {
        window.setTimeout(function () {
          save.disabled = true;
          save.textContent = "Saving entry…";
        }, 0);
      }
    });
  }
})();
