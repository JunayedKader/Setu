"""Read queries for this context.

Other apps read through these functions; they never touch this app's models directly.
"""

from dataclasses import dataclass

from apps.orders.models import Order


@dataclass(frozen=True)
class OrderSummary:
    """What other apps (payments) may know about an order."""

    id: int
    number: str
    status: str
    status_label: str
    total_paisa: int
    payment_method: str


def _summary(order: Order) -> OrderSummary:
    return OrderSummary(
        id=order.pk,
        number=order.number,
        status=order.status,
        status_label=order.get_status_display(),
        total_paisa=order.total_paisa,
        payment_method=order.payment_method,
    )


def order_summary(order_id: int) -> OrderSummary:
    return _summary(Order.objects.get(pk=order_id))


def order_summary_by_number(number: str) -> OrderSummary | None:
    order = Order.objects.filter(number=number).first()
    return _summary(order) if order is not None else None
