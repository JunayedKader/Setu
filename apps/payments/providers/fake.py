"""`fake` provider for dev and tests.

It behaves like a real hosted payment page: the customer is redirected to our own fake "pay"
page, and the outcome reaches us separately as an HMAC-signed server-side webhook. That keeps
the PAY-3 rule honest in dev and tests.
"""

import hashlib
import hmac
import json
import uuid
from collections.abc import Mapping
from typing import Any, ClassVar

from django.conf import settings
from django.urls import reverse

from apps.payments.providers.base import (
    CheckoutSession,
    RefundResult,
    SessionRequest,
    VerifiedEvent,
)

MAX_ID_LENGTH = 100  # PaymentEvent.provider_event_id / Payment.provider_txn_id


def _canonical(payload: Mapping[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()


def sign(payload: Mapping[str, Any]) -> str:
    """HMAC-SHA256 of the canonical JSON payload, hex encoded."""
    secret = settings.FAKE_PAYMENT_WEBHOOK_SECRET.encode()
    return hmac.new(secret, _canonical(payload), hashlib.sha256).hexdigest()


class FakeProvider:
    name: ClassVar[str] = "fake"
    verify_needs_network: ClassVar[bool] = False

    def create_session(self, request: SessionRequest) -> CheckoutSession:
        return CheckoutSession(redirect_url=reverse("payments:fake_pay", args=[request.txn_id]))

    def signature_valid(self, payload: Mapping[str, Any], signature: str) -> bool:
        if not settings.FAKE_PAYMENT_WEBHOOK_SECRET:
            return False  # not configured (e.g. prod): never trust a fake webhook
        return hmac.compare_digest(sign(payload), signature)

    def verify(self, payload: Mapping[str, Any], signature: str) -> VerifiedEvent | None:
        if not self.signature_valid(payload, signature):
            return None
        try:
            event = VerifiedEvent(
                event_id=str(payload["event_id"]),
                txn_id=str(payload["txn_id"]),
                amount_paisa=int(payload["amount_paisa"]),
                succeeded=payload["status"] == "succeeded",
            )
        except (KeyError, TypeError, ValueError):
            return None
        # IDs must fit their columns (max_length=100); reject rather than fail on insert.
        if not all(0 < len(i) <= MAX_ID_LENGTH for i in (event.event_id, event.txn_id)):
            return None
        return event

    def query(self, txn_id: str) -> VerifiedEvent | None:
        # The fake provider keeps no state: the outcome only ever arrives by webhook. So a
        # payment nobody completed stays open until reconciliation closes it with its order.
        return None

    def refund(self, *, txn_id: str, amount_paisa: int, reason: str) -> RefundResult:
        return RefundResult(ref=f"fake-refund-{uuid.uuid4().hex}", raw={"status": "success"})
