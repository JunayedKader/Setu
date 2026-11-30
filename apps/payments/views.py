"""Thin views: parse input → call service/selector → render."""

import contextlib
import json

from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from apps.orders import selectors as orders_selectors
from apps.payments import selectors, services
from apps.payments.models import Payment
from apps.payments.providers import UnknownProvider, get_provider


def _payment_or_404(txn_id: str) -> selectors.PaymentInfo:
    try:
        return selectors.payment_by_txn(txn_id)
    except Payment.DoesNotExist as exc:
        raise Http404 from exc


def fake_pay(request: HttpRequest, txn_id: str) -> HttpResponse:
    """The fake provider's hosted payment page."""
    payment = _payment_or_404(txn_id)
    if request.method == "POST":
        # Already settled (e.g. a double click): just show the result.
        with contextlib.suppress(services.PaymentNotPending):
            services.simulate_fake_payment(
                txn_id=txn_id, succeed=request.POST.get("outcome") != "fail"
            )
        return redirect("payments:return", txn_id=txn_id)
    order = orders_selectors.order_summary(payment.order_id)
    return render(request, "payments/fake_pay.html", {"payment": payment, "order": order})


def payment_return(request: HttpRequest, txn_id: str) -> HttpResponse:
    """Where the provider sends the browser back. Shows status only; never changes it (PAY-3)."""
    payment = _payment_or_404(txn_id)
    order = orders_selectors.order_summary(payment.order_id)
    return render(request, "payments/return.html", {"payment": payment, "order": order})


@csrf_exempt  # called by the provider's servers, which have no CSRF token; HMAC protects it
@require_POST
def webhook(request: HttpRequest, provider: str) -> HttpResponse:
    try:
        get_provider(provider)  # unknown provider → 404 before looking at the body
        payload = json.loads(request.body)
        if not isinstance(payload, dict):
            raise ValueError("payload must be a JSON object")
        outcome = services.handle_webhook(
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
