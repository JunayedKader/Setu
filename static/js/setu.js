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

  // Product page option buttons: the quantity limit follows the chosen option's stock (capped at 10,
  // CRT-3), and an old "Added" message is cleared. Without JavaScript the limit stays the first
  // option's, and the cart refuses anything over the stock with a message.
  document.addEventListener("change", function (event) {
    var radio = event.target;
    if (!radio || radio.name !== "variant_id" || !radio.hasAttribute("data-max")) return;
    var form = radio.form;
    var quantity = form && form.querySelector("input[name=quantity]");
    if (!quantity) return;
    var max = parseInt(radio.getAttribute("data-max"), 10) || 1;
    quantity.max = String(max);
    if (parseInt(quantity.value, 10) > max) quantity.value = String(max);
    var status = form.querySelector(".add-to-cart__status");
    if (status) status.textContent = "";
  });

  // Print buttons (packing slip) are hidden until this script can make them work.
  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-print]").forEach(function (button) {
      button.hidden = false;
      button.addEventListener("click", function () { window.print(); });
    });
  });
})();
