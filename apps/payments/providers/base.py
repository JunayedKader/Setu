"""The interface every payment provider implements (PAY-1).

SPEC names three operations: create_session, verify and refund. A fourth, query, asks the
provider for a transaction's current state; the reconciliation job (PAY-7) needs it.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, ClassVar, Protocol

from apps.payments.providers.http import ProviderError

__all__ = [
    "CheckoutSession",
    "NotSupported",
    "PaymentProvider",
    "ProviderError",
    "RefundResult",
    "SessionRequest",
    "VerifiedEvent",
]


class NotSupported(Exception):
    """This provider can't do that (e.g. refund a COD order online)."""


@dataclass(frozen=True)
class SessionRequest:
    """Everything a hosted payment page may need. URLs are absolute (SITE_URL)."""

    txn_id: str
    amount_paisa: int
    order_number: str
    customer_name: str
    email: str
    phone: str
    address_line: str
    area: str
    district: str
    return_url: str  # the browser comes back here, whatever the outcome
    notify_url: str  # the provider's server-to-server IPN/webhook


@dataclass(frozen=True)
class CheckoutSession:
    """Where to send the customer's browser to pay."""

    redirect_url: str


@dataclass(frozen=True)
class VerifiedEvent:
    """A payment outcome the provider confirmed server-side, reduced to what we act on.

    `raw` is the provider's verification reply (validation / query API), kept for the audit log
    (PAY-9) after secrets are removed.
    """

    event_id: str
    txn_id: str
    amount_paisa: int
    succeeded: bool
    currency: str = "BDT"  # anything else can't match a BDT order total (PAY-6)
    raw: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RefundResult:
    """The provider accepted the refund. `ref` is its reference for it."""

    ref: str
    raw: Mapping[str, Any] = field(default_factory=dict)


class PaymentProvider(Protocol):
    name: ClassVar[str]
    # True when verify() calls the provider over the network. Its webhooks are then checked
    # locally (signature) in the request and verified in a Celery task (CLAUDE.md: provider
    # calls run in Celery).
    verify_needs_network: ClassVar[bool]

    def create_session(self, request: SessionRequest) -> CheckoutSession:
        """Start a payment and return where to redirect the customer. Raises ProviderError."""
        ...

    def signature_valid(self, payload: Mapping[str, Any], signature: str) -> bool:
        """Cheap local check of a webhook's signature. No network."""
        ...

    def verify(self, payload: Mapping[str, Any], signature: str) -> VerifiedEvent | None:
        """Server-side verification (PAY-3). None means: reject, it's not genuine (PAY-5).

        Raises ProviderError if the provider can't be asked right now (retry later).
        """
        ...

    def query(self, txn_id: str) -> VerifiedEvent | None:
        """The transaction's settled outcome, or None while it's still open or unknown (PAY-7).

        Raises ProviderError if the provider can't be asked right now.
        """
        ...

    def refund(self, *, txn_id: str, amount_paisa: int, reason: str) -> RefundResult:
        """Refund a succeeded payment in full (PAY-8). Raises ProviderError or NotSupported."""
        ...
