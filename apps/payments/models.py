"""Data and simple properties only. Business logic belongs in services.py.

No card data is ever stored. Provider payloads are kept for audit with secrets removed (PAY-9).
"""

from typing import ClassVar

from django.db import models
from django.db.models import Q


class Provider(models.TextChoices):
    FAKE = "fake", "Fake (dev/tests)"
    SSLCOMMERZ = "sslcommerz", "SSLCommerz"
    STRIPE = "stripe", "Stripe"
    COD = "cod", "Cash on delivery"


class Payment(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"
        REFUNDED = "refunded", "Refunded"
        # Genuine money we couldn't apply (amount mismatch, PAY-6): staff decide.
        NEEDS_REVIEW = "needs_review", "Needs review"
        # Closed without money because its order ended (expired / cancelled), PAY-7.
        CANCELLED = "cancelled", "Cancelled"

    order = models.ForeignKey("orders.Order", on_delete=models.PROTECT, related_name="payments")
    provider = models.CharField(max_length=16, choices=Provider.choices)
    # Unique: replaying a webhook can never create or confirm a second payment (PAY-4).
    provider_txn_id = models.CharField(max_length=100, unique=True)
    amount_paisa = models.PositiveBigIntegerField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    # When the provider first reported this attempt failed. Set once and never cleared, even if
    # the payment succeeds later, so counting it gives a number that only grows: the
    # `setu_payment_failures_total` metric (Phase 11).
    failed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"{self.provider}:{self.provider_txn_id} ({self.status})"


class PaymentEvent(models.Model):
    """One received webhook/IPN. Logged even when rejected (PAY-5), so payment is nullable."""

    payment = models.ForeignKey(
        Payment, on_delete=models.PROTECT, null=True, blank=True, related_name="events"
    )
    provider = models.CharField(max_length=16, choices=Provider.choices)
    provider_event_id = models.CharField(max_length=100)
    signature_valid = models.BooleanField()
    payload = models.JSONField()
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints: ClassVar = [
            # The same *verified* event is processed once (PAY-4). Rejected events are not
            # part of the key: otherwise a forged webhook carrying a guessed event ID would
            # block the genuine event when it arrives.
            models.UniqueConstraint(
                fields=["provider", "provider_event_id"],
                condition=Q(signature_valid=True),
                name="payments_event_unique_verified",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.provider}:{self.provider_event_id}"
