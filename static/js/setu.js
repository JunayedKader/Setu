// Setu page script (Phase 8). Small and optional: every page works without it.
//
// HTMX error state: htmx doesn't swap 5xx responses or network failures, so without this a failed
// "Add to cart" or filter request would just do nothing. Show a message in the page-level alert region instead.
// (4xx responses the app sends on purpose, like a refused quantity, are normal HTMX swaps with their own message.)
(function () {
  "use strict";

  function showError(text) {
    var region = document.getElementById("htmx-error");
    if (!region) return;
    region.textContent = text;
    region.hidden = false;
  }

  function hideError() {
    var region = document.getElementById("htmx-error");
    if (region) region.hidden = true;
  }

  document.addEventListener("htmx:responseError", function () {
    showError("Something went wrong on our side. Please try again in a moment.");
  });
  document.addEventListener("htmx:sendError", function () {
    showError("We couldn't reach Setu. Check your connection and try again.");
  });
  document.addEventListener("htmx:afterRequest", function (event) {
    if (event.detail && event.detail.successful) hideError();
  });

  // Staff pages (Phase 9). Forms with data-confirm ask before submitting (cancel, refund); without
  // JavaScript they submit straight away, and the required reason field is the deliberate step.
  document.addEventListener("submit", function (event) {
    var form = event.target;
    var question = form && form.getAttribute && form.getAttribute("data-confirm");
    if (question && !window.confirm(question)) event.preventDefault();
  });

  // Print buttons (packing slip) are hidden until this script can make them work.
  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-print]").forEach(function (button) {
      button.hidden = false;
      button.addEventListener("click", function () { window.print(); });
    });
  });
})();
