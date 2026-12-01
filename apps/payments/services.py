"""Business logic (all writes) for this context.

Other apps call these functions; they never touch this app's models directly.

Rule (PAY-3): an order becomes paid only from a provider-verified outcome — a webhook/IPN that
passed verification, or the reconciliation job's query (PAY-7). Both go through _apply(). The
browser's return redirect never changes anything.

Late or second payments (genuine money for an order that is no longer awaiting payment) are
refunded automatically and the order is flagged for staff (PLAN.md decision log).
"""

import logging
import uuid
from collections.abc import Mapping
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from django.conf import settings
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from apps.orders import selectors as orders_selectors
from apps.orders import services as orders_services
from apps.payments.models import Payment, PaymentEvent
from apps.payments.providers import ONLINE, fake, get_provider
from apps.payments.providers.base import ProviderError, SessionRequest, VerifiedEvent
from apps.payments.providers.cod import CodProvider

logger = logging.getLogger(__name__)

# Keys never stored in the audit log (PAY-9). Matched as substrings, case-insensitively, at
# every nesting level.
_SECRET_KEY_PARTS = ("pass", "secret", "sign", "token", "key")
MAX_ID_LENGTH = 100

# A verified success may still be applied to a payment in these states: a customer can fail
# and then succeed on the same hosted page, and reconciliation may have closed a payment the
# customer completed afterwards. Money that really arrived is never ignored.
_OPEN = frozenset({Payment.Status.PENDING, Payment.Status.FAILED, Payment.Status.CANCELLED})
# The payment this customer can replace with a new attempt from the return page.
_RETRYABLE = _OPEN

# PAY-7: payments still pending after this long are checked with the provider.
RECONCILE_AFTER = timedelta(minutes=5)


class WebhookOutcome(StrEnum):
    PROCESSED = "processed"
    DUPLICATE = "duplicate"
    REJECTED = "rejected"  # not genuine / not ours: HTTP 400
    # Genuine, recorded, but not applied as a normal payment: the order is flagged for staff
    # (PAY-6 mismatch, or a late payment that is being refunded). HTTP 200 so the provider
    # stops retrying; the audit rows are kept.
    NEEDS_REVIEW = "needs_review"
    # Signature checked; the server-side verification runs in a Celery task. HTTP 200.
    ACCEPTED = "accepted"


class PaymentNotPending(Exception):
    pass


class PaymentUnavailable(Exception):
    """The provider couldn't start a payment right now. Nothing was charged."""


class CannotRetry(Exception):
    """This order can't be paid again (it's paid, expired or cancelled)."""


def _redact(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(k): (
                "[redacted]" if any(p in str(k).lower() for p in _SECRET_KEY_PARTS) else _redact(v)
            )
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_redact(v) for v in value]
    return value


def _absolute(path: str) -> str:
    return f"{settings.SITE_URL.rstrip('/')}{path}"


# ---------------------------------------------------------------------------- starting a payment
def _new_payment(order_id: int, provider: str) -> Payment:
    order = orders_selectors.order_summary(order_id)
    return Payment.objects.create(
        order_id=order.id,
        provider=provider,
        provider_txn_id=uuid.uuid4().hex,
        amount_paisa=order.total_paisa,
    )


def start_payment(*, order_id: int, provider: str | None = None) -> str:
    """Create a pending Payment for the order and return the provider's redirect URL.

    Calls the provider inside the caller's request (accepted exception to the Celery rule, see
    the decision log): the customer needs the URL now. Raises PaymentUnavailable if the provider
    can't be reached; the caller's transaction then rolls back the Payment (and the order).
    """
    name = provider or settings.ONLINE_PAYMENT_PROVIDER
    if name not in ONLINE:
        raise ValueError(f"{name!r} is not an online payment provider")
    impl = get_provider(name)
    payment = _new_payment(order_id, impl.name)
    order = orders_selectors.order_summary(order_id)
    contact = orders_selectors.order_contact(order_id)
    try:
        session = impl.create_session(
            SessionRequest(
                txn_id=payment.provider_txn_id,
                amount_paisa=payment.amount_paisa,
                order_number=order.number,
                customer_name=contact.name,
                email=contact.email,
                phone=contact.phone,
                address_line=contact.address_line,
                area=contact.area,
                district=contact.district,
                return_url=_absolute(reverse("payments:return", args=[payment.provider_txn_id])),
                notify_url=_absolute(reverse("payments:webhook", args=[impl.name])),
            )
        )
    except ProviderError as exc:
        raise PaymentUnavailable(str(exc)) from exc
    return session.redirect_url


def record_cod_payment(*, order_id: int) -> None:
    """A COD order's Payment, pending until the courier collects the cash (deliver_order)."""
    _new_payment(order_id, CodProvider.name)


@transaction.atomic
def retry_payment(*, txn_id: str) -> str:
    """Start a new attempt for the order of `txn_id`, while it still awaits payment.

    If an earlier attempt turns out to have succeeded too, the extra payment is refunded
    automatically (late/second payment rule).
    """
    previous = Payment.objects.select_for_update().get(provider_txn_id=txn_id)
    order = orders_selectors.order_summary(previous.order_id)
    if not order.awaiting_payment or previous.status not in _RETRYABLE:
        raise CannotRetry(order.number)
    return start_payment(order_id=order.id, provider=previous.provider)


def simulate_fake_payment(*, txn_id: str, succeed: bool) -> None:
    """What the fake provider does when the customer clicks Pay: send us a signed webhook.

    The webhook is delivered by a Celery task after this transaction commits, i.e. server to
    server and outside the customer's request, like a real provider's IPN.
    """
    from apps.payments.tasks import deliver_fake_webhook  # avoid a tasks ↔ services cycle

    payment = Payment.objects.get(provider=fake.FakeProvider.name, provider_txn_id=txn_id)
    if payment.status != Payment.Status.PENDING:
        raise PaymentNotPending(txn_id)
    payload = {
        "event_id": uuid.uuid4().hex,
        "txn_id": txn_id,
        "amount_paisa": payment.amount_paisa,
        "status": "succeeded" if succeed else "failed",
    }
    signature = fake.sign(payload)
    transaction.on_commit(lambda: deliver_fake_webhook.delay(payload, signature))


# ---------------------------------------------------------------------------- webhooks / IPNs
def _log_rejected(provider: str, payload: Mapping[str, Any], why: str) -> WebhookOutcome:
    """PAY-5: a webhook we don't trust is logged, never acted on, and isn't an idempotency key."""
    event_id = next(
        (str(payload[k]) for k in ("event_id", "val_id", "tran_id", "txn_id") if payload.get(k)),
        "",
    )
    PaymentEvent.objects.create(
        provider=provider,
        provider_event_id=event_id[:MAX_ID_LENGTH],
        signature_valid=False,
        payload=_redact(payload),
    )
    logger.warning("Rejected %s webhook: %s", provider, why)
    return WebhookOutcome.REJECTED


def receive_webhook(*, provider: str, payload: dict[str, Any], signature: str) -> WebhookOutcome:
    """Entry point for the webhook endpoint.

    Providers that verify offline (fake: HMAC) are applied right away. Providers whose
    verification is a network call (SSLCommerz: validation API) get their signature checked
    here, then are verified and applied in a Celery task (CLAUDE.md: provider calls run in
    Celery). Either way, a bad signature is rejected and logged in the request (PAY-5).
    """
    impl = get_provider(provider)
    if not impl.verify_needs_network:
        return handle_webhook(provider=provider, payload=payload, signature=signature)
    if not impl.signature_valid(payload, signature):
        return _log_rejected(provider, payload, "bad signature")
    from apps.payments.tasks import verify_webhook  # avoid a tasks ↔ services cycle

    transaction.on_commit(lambda: verify_webhook.delay(provider, payload, signature))
    return WebhookOutcome.ACCEPTED


def handle_webhook(*, provider: str, payload: dict[str, Any], signature: str) -> WebhookOutcome:
    """Verify and apply one provider webhook. Idempotent: replays change nothing (PAY-4).

    Raises ProviderError when the provider can't be asked right now (the task retries).
    """
    impl = get_provider(provider)
    verified = impl.verify(payload, signature)
    if verified is None:
        return _log_rejected(provider, payload, "verification failed")
    stored = _redact(payload)
    if verified.raw:
        stored["verification"] = _redact(verified.raw)
    return _apply(provider, verified, stored)


@transaction.atomic
def _apply(provider: str, verified: VerifiedEvent, stored: dict[str, Any]) -> WebhookOutcome:
    """Record one verified outcome and act on it. Shared by webhooks and reconciliation."""
    try:
        with transaction.atomic():  # savepoint: a duplicate mustn't break the outer block
            event = PaymentEvent.objects.create(
                provider=provider,
                provider_event_id=verified.event_id,
                signature_valid=True,
                payload=stored,
            )
    except IntegrityError:
        logger.info("Duplicate %s event %s ignored", provider, verified.event_id)
        return WebhookOutcome.DUPLICATE

    payment = (
        Payment.objects.select_for_update()
        .filter(provider=provider, provider_txn_id=verified.txn_id)
        .first()
    )
    if payment is None:
        logger.warning("Rejected %s event: unknown transaction", provider)
        return WebhookOutcome.REJECTED
    event.payment = payment
    event.save(update_fields=["payment"])

    if not verified.succeeded:
        if payment.status != Payment.Status.PENDING:
            return WebhookOutcome.DUPLICATE  # already settled; "failed" never undoes anything
        _set_status(payment, Payment.Status.FAILED)
        return WebhookOutcome.PROCESSED

    if payment.status not in _OPEN:
        return WebhookOutcome.DUPLICATE  # a different event for money we already handled

    order = orders_selectors.order_summary(payment.order_id)
    if not (
        verified.currency == "BDT"
        and verified.amount_paisa == payment.amount_paisa == order.total_paisa
    ):
        # PAY-6: never paid on a mismatch. The provider may have taken the money, so this is
        # neither "failed" nor refunded automatically: staff decide.
        _set_status(payment, Payment.Status.NEEDS_REVIEW)
        orders_services.flag_for_review(
            order_id=order.id,
            reason=(
                f"payment {payment.provider_txn_id}: amount mismatch "
                f"(paid {verified.amount_paisa} {verified.currency}, "
                f"expected {order.total_paisa} paisa)"
            ),
        )
        return WebhookOutcome.NEEDS_REVIEW

    _set_status(payment, Payment.Status.SUCCEEDED)
    try:
        # mark_paid runs in its own savepoint, so a failure leaves the rows above intact.
        applied = orders_services.mark_paid(
            order_id=order.id,
            actor=f"system:webhook:{provider}",
            reason=f"payment {payment.provider_txn_id} verified",
        )
    except orders_services.InvalidTransition:
        applied = False
    if not applied:
        # Money for an order that's no longer awaiting payment: expired, cancelled, or already
        # paid by another attempt. Its stock may be gone, so refund rather than revive.
        orders_services.flag_for_review(
            order_id=order.id,
            reason=(
                f"payment {payment.provider_txn_id} arrived for a {order.status} order, refunded"
            ),
        )
        request_refund(payment_id=payment.pk, reason="order was no longer awaiting payment")
        return WebhookOutcome.NEEDS_REVIEW
    return WebhookOutcome.PROCESSED


def _set_status(payment: Payment, status: str) -> None:
    payment.status = status
    fields = ["status", "updated_at"]
    if status == Payment.Status.FAILED and payment.failed_at is None:
        payment.failed_at = timezone.now()
        fields.append("failed_at")
    payment.save(update_fields=fields)


# ---------------------------------------------------------------------------- refunds (PAY-8)
def request_refund(*, payment_id: int, reason: str) -> None:
    """Refund a succeeded payment in full, in a Celery task after this transaction commits."""
    from apps.payments.tasks import refund_payment  # avoid a tasks ↔ services cycle

    transaction.on_commit(lambda: refund_payment.delay(payment_id, reason))


def refund(*, payment_id: int, reason: str) -> bool:
    """Ask the provider to refund one payment and record it. False if there's nothing to refund.

    The payment row stays locked during the provider call, so two runs can't both refund it.
    Raises ProviderError / NotSupported with nothing changed; the task retries.
    """
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment_id)
        if payment.status != Payment.Status.SUCCEEDED:
            return False
        result = get_provider(payment.provider).refund(
            txn_id=payment.provider_txn_id, amount_paisa=payment.amount_paisa, reason=reason
        )
        PaymentEvent.objects.create(
            payment=payment,
            provider=payment.provider,
            provider_event_id=f"refund:{result.ref or payment.provider_txn_id}"[:MAX_ID_LENGTH],
            signature_valid=True,
            payload={"refund": _redact(result.raw), "reason": reason},
        )
        _set_status(payment, Payment.Status.REFUNDED)
    logger.info("Refunded %s payment %s", payment.provider, payment.provider_txn_id)
    return True


def refund_failed(*, payment_id: int, reason: str) -> None:
    """The refund task gave up: a human has to refund this one."""
    payment = Payment.objects.get(pk=payment_id)
    orders_services.flag_for_review(
        order_id=payment.order_id,
        reason=f"refund of payment {payment.provider_txn_id} failed: {reason}"[:255],
    )


# ---------------------------------------------------------------------------- order lifecycle
# Transitions that touch money. Each one locks the order's payments FIRST and the order second
# (inside orders.services), the same order as the webhook path (_apply locks a payment, then
# mark_paid locks the order). Locking the other way round could deadlock with a webhook.
def _lock_payments(order_id: int) -> list[Payment]:
    return list(Payment.objects.select_for_update().filter(order_id=order_id).order_by("pk"))


@transaction.atomic
def cancel_order(
    *, order_id: int, actor: str, reason: str, by: orders_services.Actor = "staff"
) -> int:
    """Cancel an order (ORD-5, ORD-8) and settle its payments. Returns how many are refunded.

    Pending payments are closed as cancelled. Succeeded online payments are refunded through
    their provider in a Celery task (PAY-8). Raises orders_services.InvalidTransition if the
    order can't be cancelled from its status, or not by `by` (customers: ORD-8).

    A customer paying on the provider's page while cancelling: the payment arrives for a
    cancelled order and is refunded automatically (late-payment rule in _apply).
    """
    payments = _lock_payments(order_id)
    orders_services.cancel_order(order_id=order_id, actor=actor, reason=reason, by=by)
    refunding = 0
    for payment in payments:
        if payment.status == Payment.Status.PENDING:
            _set_status(payment, Payment.Status.CANCELLED)
        elif payment.status == Payment.Status.SUCCEEDED and payment.provider in ONLINE:
            request_refund(payment_id=payment.pk, reason=f"order cancelled: {reason}")
            refunding += 1
    return refunding


@transaction.atomic
def deliver_order(*, order_id: int, actor: str) -> None:
    """shipped → delivered; for COD the courier collected the cash, so its Payment succeeds
    (ORD-5: "payment recorded on delivery")."""
    payments = _lock_payments(order_id)
    orders_services.deliver_order(order_id=order_id, actor=actor)
    for payment in payments:
        if payment.provider == CodProvider.name and payment.status == Payment.Status.PENDING:
            _set_status(payment, Payment.Status.SUCCEEDED)


@transaction.atomic
def refund_return(*, order_id: int, actor: str, reason: str, now: datetime | None = None) -> int:
    """delivered → refunded within the return window (ORD-9). Returns how many payments are
    refunded through a provider.

    Online payments are refunded by the provider (Celery task). COD cash is handed back by staff
    outside the system, so its Payment is marked refunded right away and the refund is recorded
    as a PaymentEvent (owner decision). Raises orders_services.ReturnWindowClosed after 7 days,
    InvalidTransition if the order isn't delivered.
    """
    payments = _lock_payments(order_id)
    orders_services.refund_return(order_id=order_id, actor=actor, reason=reason, now=now)
    refunding = 0
    for payment in payments:
        if payment.status != Payment.Status.SUCCEEDED:
            continue
        if payment.provider == CodProvider.name:
            PaymentEvent.objects.create(
                payment=payment,
                provider=payment.provider,
                provider_event_id=f"refund:cash:{payment.provider_txn_id}"[:MAX_ID_LENGTH],
                signature_valid=True,
                payload={"refund": "cash handed back by staff", "actor": actor, "reason": reason},
            )
            _set_status(payment, Payment.Status.REFUNDED)
        else:
            request_refund(payment_id=payment.pk, reason=f"returned: {reason}")
            refunding += 1
    return refunding


# ---------------------------------------------------------------------------- PAY-7
def reconcile_payment(*, payment_id: int) -> bool:
    """Ask the provider about one pending payment and fix its status. True if it changed."""
    payment = Payment.objects.get(pk=payment_id)
    if payment.status != Payment.Status.PENDING:
        return False
    verified = get_provider(payment.provider).query(payment.provider_txn_id)  # outside the txn
    if verified is not None:
        outcome = _apply(
            payment.provider,
            verified,
            {"source": "reconciliation", "verification": _redact(verified.raw)},
        )
        return outcome in {WebhookOutcome.PROCESSED, WebhookOutcome.NEEDS_REVIEW}
    if orders_selectors.order_summary(payment.order_id).awaiting_payment:
        return False  # still open; the customer may pay, or the expiry job ends the order
    return _close(payment_id)


@transaction.atomic
def _close(payment_id: int) -> bool:
    """Its order ended without money: close the pending payment as cancelled."""
    payment = Payment.objects.select_for_update().get(pk=payment_id)
    if payment.status != Payment.Status.PENDING:
        return False
    _set_status(payment, Payment.Status.CANCELLED)
    return True


def reconcile_payments(*, now: datetime | None = None) -> int:
    """The scheduled job (PAY-7). Returns how many payments changed.

    Online payments pending for more than 5 minutes are checked with their provider; pending
    COD payments of cancelled orders are closed. One payment at a time, so a provider error on
    one doesn't stop the others.
    """
    now = now or timezone.now()
    pending = Payment.objects.filter(status=Payment.Status.PENDING)
    online_ids = list(
        pending.filter(provider__in=ONLINE, created_at__lte=now - RECONCILE_AFTER)
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    changed = 0
    for payment_id in online_ids:
        try:
            changed += reconcile_payment(payment_id=payment_id)
        except Exception:
            logger.exception("Could not reconcile payment %s", payment_id)
    cod = dict(pending.filter(provider=CodProvider.name).values_list("pk", "order_id"))
    ended = orders_selectors.ended_order_ids(set(cod.values()))
    for payment_id, order_id in cod.items():
        if order_id in ended:
            changed += _close(payment_id)
    return changed
