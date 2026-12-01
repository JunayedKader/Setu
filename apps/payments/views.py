"""Thin views: parse input → call service/selector → render."""

import contextlib
import json
from typing import Any

from django.contrib import messages
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST

from apps.orders import selectors as orders_selectors
from apps.payments import selectors, services
from apps.payments.models import Payment
from apps.payments.providers import UnknownProvider, get_provider
from config import ratelimit


def _payment_or_404(txn_id: str) -> selectors.PaymentInfo:
    try:
        return selectors.payment_by_txn(txn_id)
    except Payment.DoesNotExist as exc:
        raise Http404 from exc


def fake_pay(request: HttpRequest, txn_id: str) -> HttpResponse:
    """The fake provider's hosted payment page."""
    payment = _payment_or_404(txn_id)
    if payment.provider != "fake":
        raise Http404
    if request.method == "POST":
        # Already settled (e.g. a double click): just show the result.
        with contextlib.suppress(services.PaymentNotPending):
            services.simulate_fake_payment(
                txn_id=txn_id, succeed=request.POST.get("outcome") != "fail"
            )
        return redirect("payments:return", txn_id=txn_id)
    order = orders_selectors.order_summary(payment.order_id)
    return render(request, "payments/fake_pay.html", {"payment": payment, "order": order})


# The provider's page sends the browser back with a cross-site form POST, which carries no CSRF
# token. Safe to exempt: this view never changes anything, whatever is posted (PAY-3).
@csrf_exempt
@require_http_methods(["GET", "POST"])
def payment_return(request: HttpRequest, txn_id: str) -> HttpResponse:
    """Where the provider sends the browser back. Shows status only; never changes it (PAY-3)."""
    payment = _payment_or_404(txn_id)
    if request.method == "POST":
        return redirect("payments:return", txn_id=txn_id)  # POST → GET, so refresh works
    order = orders_selectors.order_summary(payment.order_id)
    can_retry = order.awaiting_payment and payment.status in {"pending", "failed", "cancelled"}
    return render(
        request,
        "payments/return.html",
        {"payment": payment, "order": order, "can_retry": can_retry},
    )


@require_POST
@ratelimit.checkout_limited  # shares checkout's budget: it starts a new payment too
def retry(request: HttpRequest, txn_id: str) -> HttpResponse:
    """The return page's "Try again": a new payment attempt for the same order."""
    _payment_or_404(txn_id)
    try:
        url = services.retry_payment(txn_id=txn_id)
    except services.CannotRetry:
        messages.error(request, "This order can no longer be paid.")
        return redirect("payments:return", txn_id=txn_id)
    except services.PaymentUnavailable:
        messages.error(request, "We couldn't reach the payment provider. Please try again.")
        return redirect("payments:return", txn_id=txn_id)
    return redirect(url)


def _parse(request: HttpRequest) -> dict[str, Any]:
    """JSON body (fake) or a form-encoded body (SSLCommerz IPN). Raises ValueError."""
    if request.content_type == "application/json":
        payload = json.loads(request.body)
        if not isinstance(payload, dict):
            raise ValueError("payload must be a JSON object")
        return payload
    return {k: request.POST.get(k, "") for k in request.POST}


@csrf_exempt  # called by the provider's servers, which have no CSRF token; signatures protect it
@require_POST
@ratelimit.webhook_limited  # 120 a minute per provider and IP; refused before any row is written
def webhook(request: HttpRequest, provider: str) -> HttpResponse:
    try:
        get_provider(provider)  # unknown provider → 404 before looking at the body
        payload = _parse(request)
        outcome = services.receive_webhook(
            provider=provider,
            payload=payload,
            signature=request.headers.get("X-Setu-Signature", ""),
        )
    except UnknownProvider as exc:
        raise Http404 from exc
    except ValueError:  # includes JSONDecodeError
        return JsonResponse({"status": "rejected"}, status=400)
    status = 400 if outcome is services.WebhookOutcome.REJECTED else 200
    return JsonResponse({"status": outcome.value}, status=status)
