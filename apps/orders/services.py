"""Business logic (all writes) for this context.

Other apps call these functions; they never touch this app's models directly.

Every status change goes through _transition(), which checks _ALLOWED and records an
OrderStatusEvent (ORD-6). Callers lock the order row first (select_for_update), so two writers
(e.g. the payment webhook and the expiry job) are serialised and only one of them wins.
"""

import logging
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from django.db import connection, transaction
from django.utils import timezone

from apps.accounts import selectors as accounts_selectors
from apps.catalog import selectors as catalog_selectors
from apps.inventory import selectors as inventory_selectors
from apps.inventory import services as inventory_services
from apps.orders.models import Order, OrderItem, OrderStatusEvent

logger = logging.getLogger(__name__)

Zone = Literal["dhaka", "outside"]

# SHP-1 / SHP-2: flat rate by zone, free from ৳3,000 subtotal.
SHIPPING_PAISA: dict[Zone, int] = {"dhaka": 6_000, "outside": 12_000}
FREE_SHIPPING_FROM_PAISA = 300_000  # ৳3,000
# PAY-10: cash on delivery is offered for order totals up to and including ৳10,000.
COD_MAX_TOTAL_PAISA = 1_000_000

EXPIRY_ACTOR = "system:expiry"

# Allowed transitions so far. Phase 7 completes the ORD-5 state machine (packed, shipped, ...).
_ALLOWED: dict[str, set[str]] = {
    Order.Status.PENDING_PAYMENT: {Order.Status.PAID, Order.Status.EXPIRED},
    Order.Status.PENDING_CONFIRMATION: {Order.Status.CONFIRMED, Order.Status.CANCELLED},
    # Staff cancel a paid order; payments refunds it (PAY-8). packed → cancelled: Phase 7.
    Order.Status.PAID: {Order.Status.CANCELLED},
}


class LinesUnavailable(Exception):
    """Some lines can't be ordered (gone, inactive or out of stock). No order was created."""

    def __init__(self, variant_ids: Sequence[int]) -> None:
        self.variant_ids = sorted(set(variant_ids))
        super().__init__(f"Unavailable variants: {self.variant_ids}")


class EmailNotVerified(Exception):
    """ACC-2: a logged-in customer must verify their email before placing an order."""


class CodNotAvailable(Exception):
    """PAY-10: the order total is above the cash-on-delivery limit. No order was created."""


class InvalidTransition(Exception):
    def __init__(self, from_status: str, to_status: str) -> None:
        super().__init__(f"Illegal order transition {from_status} -> {to_status}")


@dataclass(frozen=True)
class Contact:
    email: str
    phone: str


@dataclass(frozen=True)
class Quote:
    """What an order will cost. Checkout shows it; place_order charges exactly this."""

    subtotal_paisa: int
    shipping_paisa: int

    @property
    def total_paisa(self) -> int:
        return self.subtotal_paisa + self.shipping_paisa

    @property
    def cod_available(self) -> bool:
        return cod_available(self.total_paisa)


def shipping_for(zone: Zone, subtotal_paisa: int) -> int:
    if subtotal_paisa >= FREE_SHIPPING_FROM_PAISA:
        return 0
    return SHIPPING_PAISA[zone]


def cod_available(total_paisa: int) -> bool:
    return total_paisa <= COD_MAX_TOTAL_PAISA


def quote(*, subtotal_paisa: int, zone: Zone) -> Quote:
    return Quote(subtotal_paisa=subtotal_paisa, shipping_paisa=shipping_for(zone, subtotal_paisa))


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


def _transition(order: Order, to_status: str, *, actor: str, reason: str) -> None:
    """Move a LOCKED order to `to_status` and record it (ORD-6), or raise InvalidTransition."""
    if to_status not in _ALLOWED.get(order.status, set()):
        raise InvalidTransition(order.status, to_status)
    from_status = order.status
    order.status = to_status
    order.save(update_fields=["status", "updated_at"])
    _record(order, from_status=from_status, actor=actor, reason=reason)


def _locked(order_id: int) -> Order:
    return Order.objects.select_for_update().get(pk=order_id)


@transaction.atomic
def place_order(
    *,
    lines: Sequence[tuple[int, int]],
    contact: Contact,
    shipping_address: dict[str, str],
    zone: Zone,
    payment_method: str = Order.PaymentMethod.ONLINE,
    user_id: int | None = None,
    actor: str = "customer",
) -> Order:
    """Create an order in its starting state and reserve its stock (ORD-2).

    Online orders start `pending_payment` and hold stock for 15 minutes (INV-2); COD orders start
    `pending_confirmation` and hold it for 24 hours (INV-5). COD is refused above ৳10,000
    (PAY-10). Name, SKU and unit price are copied into each OrderItem so later catalog changes
    never alter the order. If any line can't be reserved, everything rolls back and
    LinesUnavailable names the failed lines (ORD-3). Guests (user_id=None) may order; account
    holders must have verified their email (ACC-2).
    """
    if payment_method not in Order.PaymentMethod.values:
        raise ValueError(f"Unknown payment method {payment_method!r}")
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

    price = quote(
        subtotal_paisa=sum(snapshots[vid].price_paisa * qty for vid, qty in quantities.items()),
        zone=zone,
    )
    is_cod = payment_method == Order.PaymentMethod.COD
    if is_cod and not price.cod_available:
        raise CodNotAvailable
    now = timezone.now()
    order = Order.objects.create(
        number=_next_order_number(now),
        user_id=user_id,
        status=Order.Status.PENDING_CONFIRMATION if is_cod else Order.Status.PENDING_PAYMENT,
        payment_method=payment_method,
        contact_email=contact.email,
        contact_phone=contact.phone,
        subtotal_paisa=price.subtotal_paisa,
        shipping_paisa=price.shipping_paisa,
        total_paisa=price.total_paisa,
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
    ttl = (
        inventory_services.COD_RESERVATION_TTL
        if is_cod
        else inventory_services.ONLINE_RESERVATION_TTL
    )
    try:
        inventory_services.reserve(
            order_id=order.pk, lines=sorted(quantities.items()), expires_at=now + ttl
        )
    except inventory_services.InsufficientStock as exc:
        raise LinesUnavailable(exc.variant_ids) from exc
    return order


@transaction.atomic
def mark_paid(*, order_id: int, actor: str, reason: str) -> bool:
    """pending_payment → paid and commit its stock (INV-3). Returns False if already paid.

    Called only by payments after server-side verification (PAY-3), never from a redirect.
    """
    order = _locked(order_id)
    if order.status == Order.Status.PAID:
        return False
    _transition(order, Order.Status.PAID, actor=actor, reason=reason)
    inventory_services.commit(order_id=order.pk)
    return True


@transaction.atomic
def confirm_cod(*, order_id: int, actor: str) -> bool:
    """Staff confirm a COD order: pending_confirmation → confirmed, stock committed (INV-3).

    Returns False if it was already confirmed. Raises InvalidTransition for any other status
    (e.g. already cancelled by the 24-hour job, or an online order).
    """
    order = _locked(order_id)
    if order.status == Order.Status.CONFIRMED:
        return False
    _transition(order, Order.Status.CONFIRMED, actor=actor, reason="COD order confirmed")
    inventory_services.commit(order_id=order.pk)
    return True


@transaction.atomic
def cancel_paid_order(*, order_id: int, actor: str, reason: str) -> None:
    """Staff cancel a paid order: paid → cancelled, committed stock back on sale (ORD-5).

    Raises InvalidTransition unless the order is `paid`. The refund (PAY-8) is not done here:
    payments.services.cancel_and_refund calls this, then refunds in the same transaction.
    """
    order = _locked(order_id)
    _transition(order, Order.Status.CANCELLED, actor=actor, reason=reason)
    inventory_services.restock(order_id=order.pk)


@transaction.atomic
def flag_for_review(*, order_id: int, reason: str) -> None:
    """Mark an order as needing a human (PAY-6 and friends). Keeps the first reason given;
    later ones are appended, so nothing is lost."""
    order = Order.objects.select_for_update().get(pk=order_id)
    reasons = [r for r in [*order.review_reason.split("; "), reason] if r]
    order.needs_review = True
    order.review_reason = "; ".join(dict.fromkeys(reasons))[:255]
    order.save(update_fields=["needs_review", "review_reason", "updated_at"])
    logger.warning("Order %s flagged for review: %s", order.number, reason)


_EXPIRY: dict[str, tuple[str, str]] = {
    Order.Status.PENDING_PAYMENT: (Order.Status.EXPIRED, "payment not received within 15 minutes"),
    Order.Status.PENDING_CONFIRMATION: (Order.Status.CANCELLED, "not confirmed within 24 hours"),
}


@transaction.atomic
def expire_order(*, order_id: int, now: datetime | None = None) -> bool:
    """Expire (online, INV-2) or cancel (COD, INV-5) one order whose reservation timed out.

    Releases its stock. Returns False and changes nothing if the order has moved on meanwhile
    (paid, confirmed) or its reservation hasn't expired: the order row lock serialises this with
    mark_paid / confirm_cod, so exactly one of them wins.
    """
    now = now or timezone.now()
    order = _locked(order_id)
    if order.status not in _EXPIRY or not inventory_selectors.reservation_expired(
        order_id=order.pk, now=now
    ):
        return False
    to_status, reason = _EXPIRY[order.status]
    _transition(order, to_status, actor=EXPIRY_ACTOR, reason=reason)
    inventory_services.release(order_id=order.pk)
    return True


def expire_stale_orders(*, now: datetime | None = None) -> int:
    """The scheduled job (INV-2, INV-5): expire every timed-out order. Returns how many.

    One transaction per order, so one failing order doesn't block or roll back the others.
    """
    now = now or timezone.now()
    expired = 0
    for order_id in inventory_selectors.expired_order_ids(now):
        try:
            expired += expire_order(order_id=order_id, now=now)
        except Exception:
            logger.exception("Could not expire order %s", order_id)
    return expired
