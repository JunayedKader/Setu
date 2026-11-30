"""Read queries for this context.

Other apps read through these functions; they never touch this app's models directly.
"""

from dataclasses import dataclass

from apps.payments.models import Payment


@dataclass(frozen=True)
class PaymentInfo:
    txn_id: str
    order_id: int
    amount_paisa: int
    status: str


def payment_by_txn(txn_id: str) -> PaymentInfo:
    """Raises Payment.DoesNotExist for an unknown transaction."""
    p = Payment.objects.get(provider_txn_id=txn_id)
    return PaymentInfo(
        txn_id=p.provider_txn_id, order_id=p.order_id, amount_paisa=p.amount_paisa, status=p.status
    )
