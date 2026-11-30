"""Business logic (all writes) for this context.

Other apps call these functions; they never touch this app's models directly.

Rule (PAY-3): an order becomes paid only from handle_webhook, after the provider verified the
event server-side. The browser's return redirect never changes anything.
"""

import logging
import uuid
from enum import StrEnum
from typing import Any

from django.db import IntegrityError, transaction

from apps.orders import selectors as orders_selectors
from apps.orders import services as orders_services
from apps.payments.models import Payment, PaymentEvent
from apps.payments.providers import fake, get_provider

logger = logging.getLogger(__name__)

# Keys never stored in the audit log (PAY-9). Matched as substrings, case-insensitively.
_SECRET_KEY_PARTS = ("pass", "secret", "signature", "token", "key")


class WebhookOutcome(StrEnum):
    PROCESSED = "processed"
    DUPLICATE = "duplicate"
    REJECTED = "rejected"  # not genuine / not ours: HTTP 400
    # Genuine, recorded, but not applied: the order needs a human (PAY-6, late payment). HTTP 200
    # so the provider stops retrying; the audit rows are kept.
    NEEDS_REVIEW = "needs_review"


class PaymentNotPending(Exception):
    pass


def _redact(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        k: ("[redacted]" if any(p in k.lower() for p in _SECRET_KEY_PARTS) else v)
        for k, v in payload.items()
    }


def start_payment(*, order_id: int, provider: str = "fake") -> str:
    """Create a pending Payment for the order and return the provider's redirect URL."""
    impl = get_provider(provider)
    order = orders_selectors.order_summary(order_id)
    payment = Payment.objects.create(
        order_id=order.id,
        provider=impl.name,
        provider_txn_id=uuid.uuid4().hex,
        amount_paisa=order.total_paisa,
    )
    session = impl.create_session(
        txn_id=payment.provider_txn_id, amount_paisa=payment.amount_paisa, order_number=order.number
    )
    return session.redirect_url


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


def handle_webhook(*, provider: str, payload: dict[str, Any], signature: str) -> WebhookOutcome:
    """Verify and apply one provider webhook. Idempotent: replays change nothing (PAY-4)."""
    impl = get_provider(provider)
    verified = impl.verify(payload, signature)
    stored = _redact(payload)

    with transaction.atomic():
        if verified is None:
            # Logged (PAY-5) but never acted on. Not part of the idempotency key.
            PaymentEvent.objects.create(
                provider=provider,
                provider_event_id=str(payload.get("event_id", ""))[:100],
                signature_valid=False,
                payload=stored,
            )
            logger.warning("Rejected %s webhook: verification failed", provider)
            return WebhookOutcome.REJECTED

        try:
            with transaction.atomic():  # savepoint: a duplicate mustn't break the outer block
                event = PaymentEvent.objects.create(
                    provider=provider,
                    provider_event_id=verified.event_id,
                    signature_valid=True,
                    payload=stored,
                )
        except IntegrityError:
            logger.info("Duplicate %s webhook %s ignored", provider, verified.event_id)
            return WebhookOutcome.DUPLICATE

        payment = (
            Payment.objects.select_for_update()
            .filter(provider=provider, provider_txn_id=verified.txn_id)
            .first()
        )
        if payment is None:
            logger.warning("Rejected %s webhook: unknown transaction", provider)
            return WebhookOutcome.REJECTED
        event.payment = payment
        event.save(update_fields=["payment"])

        if payment.status != Payment.Status.PENDING:
            # A different event for a transaction we already settled.
            return WebhookOutcome.DUPLICATE

        if not verified.succeeded:
            payment.status = Payment.Status.FAILED
            payment.save(update_fields=["status", "updated_at"])
            return WebhookOutcome.PROCESSED

        order = orders_selectors.order_summary(payment.order_id)
        if not verified.amount_paisa == payment.amount_paisa == order.total_paisa:
            # PAY-6: never mark paid on a mismatch. The payment is closed as failed so it is
            # visible and retries stop; the staff review flag comes in Phase 6.
            payment.status = Payment.Status.FAILED
            payment.save(update_fields=["status", "updated_at"])
            logger.error("Amount mismatch on %s txn %s", provider, payment.provider_txn_id)
            return WebhookOutcome.NEEDS_REVIEW

        payment.status = Payment.Status.SUCCEEDED
        payment.save(update_fields=["status", "updated_at"])
        try:
            # mark_paid runs in its own savepoint, so a failure here leaves the event and
            # payment rows above intact.
            orders_services.mark_paid(
                order_id=payment.order_id,
                actor=f"system:webhook:{provider}",
                reason=f"payment {payment.provider_txn_id} verified",
            )
        except orders_services.InvalidTransition:
            # Money arrived for an order that is no longer awaiting payment (e.g. expired).
            # Keep the record; the refund-or-revive rule is decided in Phase 6.
            logger.error(
                "Verified %s payment %s for order %s, which is no longer pending payment",
                provider,
                payment.provider_txn_id,
                order.number,
            )
            return WebhookOutcome.NEEDS_REVIEW
        return WebhookOutcome.PROCESSED
