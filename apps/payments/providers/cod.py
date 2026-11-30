"""`cod` provider: cash on delivery (PAY-2).

There's no hosted page, no webhook and nothing to ask a provider about: the courier collects the
cash. A COD order gets a pending Payment when it's placed; it's marked succeeded on delivery
(ORD-5, payments.services.deliver_order). The methods exist so COD fits the one
PaymentProvider interface (PAY-1).
"""

from collections.abc import Mapping
from typing import Any, ClassVar

from apps.payments.providers.base import (
    CheckoutSession,
    NotSupported,
    RefundResult,
    SessionRequest,
    VerifiedEvent,
)


class CodProvider:
    name: ClassVar[str] = "cod"
    verify_needs_network: ClassVar[bool] = False

    def create_session(self, request: SessionRequest) -> CheckoutSession:
        raise NotSupported("Cash on delivery has no payment page")

    def signature_valid(self, payload: Mapping[str, Any], signature: str) -> bool:
        return False  # COD never sends webhooks, so any "COD webhook" is forged

    def verify(self, payload: Mapping[str, Any], signature: str) -> VerifiedEvent | None:
        return None

    def query(self, txn_id: str) -> VerifiedEvent | None:
        return None

    def refund(self, *, txn_id: str, amount_paisa: int, reason: str) -> RefundResult:
        # Cash is collected on delivery; a cash refund (a return, ORD-9) is handed back by staff.
        raise NotSupported("Cash on delivery can't be refunded online")
