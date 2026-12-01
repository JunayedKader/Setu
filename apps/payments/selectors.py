"""Read queries for this context.

Other apps read through these functions; they never touch this app's models directly.
"""

from dataclasses import dataclass

from django.db.models import Count

from apps.payments.models import Payment, Provider

# Providers whose attempts can fail (COD is never "failed"; it's cancelled or delivered).
ONLINE_PROVIDERS = tuple(p for p in Provider.values if p != Provider.COD)


@dataclass(frozen=True)
class PaymentInfo:
    txn_id: str
    order_id: int
    provider: str
    amount_paisa: int
    status: str
    status_label: str


def _info(p: Payment) -> PaymentInfo:
    return PaymentInfo(
        txn_id=p.provider_txn_id,
        order_id=p.order_id,
        provider=p.provider,
        amount_paisa=p.amount_paisa,
        status=p.status,
        status_label=p.get_status_display(),
    )


def payment_by_txn(txn_id: str) -> PaymentInfo:
    """Raises Payment.DoesNotExist for an unknown transaction."""
    return _info(Payment.objects.get(provider_txn_id=txn_id))


def payments_for_order(order_id: int) -> list[PaymentInfo]:
    """Every payment attempt of an order, oldest first (admin, order pages)."""
    return [_info(p) for p in Payment.objects.filter(order_id=order_id).order_by("pk")]


def failure_counts_by_provider() -> dict[str, int]:
    """Payment attempts the provider reported failed, ever, by provider (the
    `setu_payment_failures_total` metric). Counts `failed_at`, which is never cleared, so the
    number only grows even when a failed attempt succeeds later."""
    rows = (
        Payment.objects.filter(failed_at__isnull=False)
        .values("provider")
        .annotate(n=Count("pk"))
        .order_by()
    )
    counts = {provider: 0 for provider in ONLINE_PROVIDERS}
    for row in rows:
        counts[row["provider"]] = row["n"]
    return counts
