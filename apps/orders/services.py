"""Business logic (all writes) for this context.

Other apps call these functions; they never touch this app's models directly.
"""

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from django.db import connection, transaction
from django.utils import timezone

from apps.accounts import selectors as accounts_selectors
from apps.catalog import selectors as catalog_selectors
from apps.inventory import services as inventory_services
from apps.orders.models import Order, OrderItem, OrderStatusEvent

Zone = Literal["dhaka", "outside"]

# SHP-1 / SHP-2. Minimal version for the walking skeleton; Phase 5 completes shipping.
SHIPPING_PAISA: dict[Zone, int] = {"dhaka": 6_000, "outside": 12_000}
FREE_SHIPPING_FROM_PAISA = 300_000  # ৳3,000

# Allowed transitions so far. Phase 7 turns this into the full ORD-5 state machine.
_ALLOWED: dict[str, set[str]] = {
    Order.Status.PENDING_PAYMENT: {Order.Status.PAID},
}


class LinesUnavailable(Exception):
    """Some lines can't be ordered (gone, inactive or out of stock). No order was created."""

    def __init__(self, variant_ids: Sequence[int]) -> None:
        self.variant_ids = sorted(set(variant_ids))
        super().__init__(f"Unavailable variants: {self.variant_ids}")


class EmailNotVerified(Exception):
    """ACC-2: a logged-in customer must verify their email before placing an order."""


class InvalidTransition(Exception):
    def __init__(self, from_status: str, to_status: str) -> None:
        super().__init__(f"Illegal order transition {from_status} -> {to_status}")


@dataclass(frozen=True)
class Contact:
    email: str
    phone: str


def shipping_for(zone: Zone, subtotal_paisa: int) -> int:
    if subtotal_paisa >= FREE_SHIPPING_FROM_PAISA:
        return 0
    return SHIPPING_PAISA[zone]


def _next_order_number(now: datetime) -> str:
    """SETU-YYYY-NNNNNN (ORD-4). One continuous Postgres sequence; it never resets yearly.

    A sequence hands out each value once, even under concurrency. Values used by rolled-back
    transactions are lost, so numbers can have gaps — fine for order numbers.
    """
    with connection.cursor() as cursor:
        cursor.execute("SELECT nextval('orders_order_number_seq')")
        (value,) = cursor.fetchone()
    year = timezone.localtime(now).year  # Asia/Dhaka year, as the customer sees it
    return f"SETU-{year}-{value:06d}"


def _record(order: Order, *, from_status: str, actor: str, reason: str) -> None:
    OrderStatusEvent.objects.create(
        order=order, from_status=from_status, to_status=order.status, actor=actor, reason=reason
    )


@transaction.atomic
def place_order(
    *,
    lines: Sequence[tuple[int, int]],
    contact: Contact,
    shipping_address: dict[str, str],
    zone: Zone,
    user_id: int | None = None,
    actor: str = "customer",
) -> Order:
    """Create an online-payment order and reserve its stock (ORD-2), or raise LinesUnavailable.

    Name, SKU and unit price are copied into each OrderItem so later catalog changes never alter
    the order. If any line can't be reserved, the whole transaction rolls back (ORD-3).
    Guests (user_id=None) may order; account holders must have verified their email (ACC-2).
    """
    if user_id is not None and not accounts_selectors.can_place_order(user_id):
        raise EmailNotVerified
    quantities = Counter[int]()
    for variant_id, qty in lines:
        if qty < 1:
            raise ValueError("Quantities must be at least 1")
        quantities[variant_id] += qty
    if not quantities:
        raise ValueError("An order needs at least one line")

    snapshots = catalog_selectors.variant_snapshots(quantities)
    unavailable = [
        vid for vid in quantities if vid not in snapshots or not snapshots[vid].is_available
    ]
    if unavailable:
        raise LinesUnavailable(unavailable)

    subtotal = sum(snapshots[vid].price_paisa * qty for vid, qty in quantities.items())
    shipping = shipping_for(zone, subtotal)
    now = timezone.now()
    order = Order.objects.create(
        number=_next_order_number(now),
        user_id=user_id,
        status=Order.Status.PENDING_PAYMENT,
        payment_method=Order.PaymentMethod.ONLINE,
        contact_email=contact.email,
        contact_phone=contact.phone,
        subtotal_paisa=subtotal,
        shipping_paisa=shipping,
        total_paisa=subtotal + shipping,
        shipping_address=shipping_address,
    )
    OrderItem.objects.bulk_create(
        OrderItem(
            order=order,
            variant_id=vid,
            product_name=snapshots[vid].product_name,
            sku=snapshots[vid].sku,
            unit_price_paisa=snapshots[vid].price_paisa,
            quantity=qty,
        )
        for vid, qty in sorted(quantities.items())
    )
    _record(order, from_status="", actor=actor, reason="order placed")
    try:
        inventory_services.reserve(
            order_id=order.pk,
            lines=sorted(quantities.items()),
            expires_at=now + inventory_services.ONLINE_RESERVATION_TTL,
        )
    except inventory_services.InsufficientStock as exc:
        raise LinesUnavailable(exc.variant_ids) from exc
    return order


@transaction.atomic
def mark_paid(*, order_id: int, actor: str, reason: str) -> bool:
    """pending_payment → paid and commit its stock (INV-3). Returns False if already paid.

    Called only by payments after server-side verification (PAY-3), never from a redirect.
    """
    order = Order.objects.select_for_update().get(pk=order_id)
    if order.status == Order.Status.PAID:
        return False
    if Order.Status.PAID not in _ALLOWED.get(order.status, set()):
        raise InvalidTransition(order.status, Order.Status.PAID)
    from_status = order.status
    order.status = Order.Status.PAID
    order.save(update_fields=["status", "updated_at"])
    _record(order, from_status=from_status, actor=actor, reason=reason)
    inventory_services.commit(order_id=order.pk)
    return True
