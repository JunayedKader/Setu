"""The interface every payment provider implements (PAY-1).

Phase 1 needs only create_session and verify; refund arrives with real providers in Phase 6.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, ClassVar, Protocol


@dataclass(frozen=True)
class CheckoutSession:
    """Where to send the customer's browser to pay."""

    redirect_url: str


@dataclass(frozen=True)
class VerifiedEvent:
    """A webhook/IPN whose authenticity the provider confirmed, reduced to what we act on."""

    event_id: str
    txn_id: str
    amount_paisa: int
    succeeded: bool


class PaymentProvider(Protocol):
    name: ClassVar[str]

    def create_session(
        self, *, txn_id: str, amount_paisa: int, order_number: str
    ) -> CheckoutSession:
        """Start a payment and return where to redirect the customer."""
        ...

    def verify(self, payload: Mapping[str, Any], signature: str) -> VerifiedEvent | None:
        """Server-side verification (PAY-3). None means: reject, it's not genuine (PAY-5)."""
        ...
