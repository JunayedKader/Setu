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

    @property
    def awaiting_payment(self) -> bool:
        return self.status == Order.Status.PENDING_PAYMENT


# Orders that ended without being fulfilled: a payment still open for one of them is stale.
_ENDED = (Order.Status.EXPIRED, Order.Status.CANCELLED)


def _summary(order: Order) -> OrderSummary:
    return OrderSummary(
        id=order.pk,
        number=order.number,
        status=order.status,
        status_label=order.get_status_display(),
        total_paisa=order.total_paisa,
        payment_method=order.payment_method,
    )


def ended_order_ids(order_ids: set[int]) -> set[int]:
    """Which of these orders are expired or cancelled."""
    if not order_ids:
        return set()
    return set(
        Order.objects.filter(pk__in=order_ids, status__in=_ENDED).values_list("pk", flat=True)
    )


@dataclass(frozen=True)
class OrderContact:
    """Who pays and where it goes: what a hosted payment page asks for."""

    name: str
    email: str
    phone: str
    address_line: str
    area: str
    district: str


def order_contact(order_id: int) -> OrderContact:
    order = Order.objects.only("contact_email", "contact_phone", "shipping_address").get(
        pk=order_id
    )
    address = order.shipping_address or {}
    return OrderContact(
        name=str(address.get("name", "")),
        email=order.contact_email,
        phone=order.contact_phone,
        address_line=str(address.get("address_line", "")),
        area=str(address.get("area", "")),
        district=str(address.get("district", "")),
    )


def order_summary(order_id: int) -> OrderSummary:
    return _summary(Order.objects.get(pk=order_id))


def order_summary_by_number(number: str) -> OrderSummary | None:
    order = Order.objects.filter(number=number).first()
    return _summary(order) if order is not None else None
