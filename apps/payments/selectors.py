"""Read queries for this context.

Other apps read through these functions; they never touch this app's models directly.
"""

from dataclasses import dataclass

from apps.payments.models import Payment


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
