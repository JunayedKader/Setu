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
})();
