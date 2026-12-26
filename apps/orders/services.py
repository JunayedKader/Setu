"""Business logic (all writes) for this context.

Other apps call these functions; they never touch this app's models directly.

ORD-5 is the state machine in _ALLOWED. Every status change goes through _transition(), which
checks it, records an OrderStatusEvent (ORD-6) and queues the customer's email (NTF-1). Callers
lock the order row first (select_for_update), so two writers (e.g. the payment webhook and the
expiry job) are serialised and only one of them wins.

Payments-side effects of a transition (refunds, closing or settling Payments) are orchestrated
by payments.services, which calls in here: orders never imports payments.
"""

import logging
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from django.conf import settings
from django.db import connection, transaction
from django.urls import reverse
from django.utils import timezone

from apps.accounts import selectors as accounts_selectors
from apps.catalog import selectors as catalog_selectors
from apps.inventory import selectors as inventory_selectors
from apps.inventory import services as inventory_services
from apps.notifications import services as notifications
from apps.orders import links, selectors
from apps.orders.models import Order, OrderItem, OrderNote, OrderStatusEvent

logger = logging.getLogger(__name__)

Zone = Literal["dhaka", "outside"]
# Who asks for a change. Customers (and guests through their order link) may only cancel an
# order that awaits payment or confirmation (ORD-8); everything else is staff or the system.
Actor = Literal["customer", "staff", "system"]

# SHP-1 / SHP-2: flat rate by zone, free from ৳3,000 subtotal.
SHIPPING_PAISA: dict[Zone, int] = {"dhaka": 6_000, "outside": 12_000}
FREE_SHIPPING_FROM_PAISA = 300_000  # ৳3,000
# PAY-10: cash on delivery is offered for order totals up to and including ৳10,000.
COD_MAX_TOTAL_PAISA = 1_000_000

EXPIRY_ACTOR = "system:expiry"

# ORD-9: a delivered order can be refunded for 7 days after delivery, not later.
RETURN_WINDOW = timedelta(days=7)

NOTE_MAX_LENGTH = 1000

S = Order.Status
# ORD-5, the whole state machine. Any transition not listed here raises InvalidTransition.
_ALLOWED: dict[str, frozenset[str]] = {
    # Online payment
    S.PENDING_PAYMENT: frozenset({S.PAID, S.EXPIRED, S.CANCELLED}),
    S.PAID: frozenset({S.PACKED, S.CANCELLED}),  # cancel: stock back, refund (PAY-8)
    # Cash on delivery
    S.PENDING_CONFIRMATION: frozenset({S.CONFIRMED, S.CANCELLED}),
    S.CONFIRMED: frozenset({S.PACKED, S.CANCELLED}),  # cancel: stock back, nothing collected
    # Shared
    S.PACKED: frozenset({S.SHIPPED, S.CANCELLED}),
    S.SHIPPED: frozenset({S.DELIVERED}),
    S.DELIVERED: frozenset({S.REFUNDED}),  # within RETURN_WINDOW (ORD-9)
    # Final states
    S.EXPIRED: frozenset(),
    S.CANCELLED: frozenset(),
    S.REFUNDED: frozenset(),
}
# ORD-8: the only states a customer may cancel from. After that, only staff can cancel.
CUSTOMER_CANCELLABLE = frozenset({S.PENDING_PAYMENT, S.PENDING_CONFIRMATION})
# Cancelling from these gives back committed stock (restock); from the pending states the stock
# is still only reserved (release).
_COMMITTED_STOCK = frozenset({S.PAID, S.CONFIRMED, S.PACKED})
# Cancelling an online order from these states means the customer paid: it's refunded.
_PAID_STATES = frozenset({S.PAID, S.PACKED})

# NTF-1: the email each transition sends (placing an order sends "order_placed"). Transitions
# not listed here (packed, COD confirmed, delivered, expired) send nothing.
_EMAILS: dict[str, str] = {
    S.PAID: "payment_confirmed",
    S.SHIPPED: "order_shipped",
    S.CANCELLED: "order_cancelled",
    S.REFUNDED: "order_refunded",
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
    def __init__(self, from_status: str, to_status: str, why: str = "") -> None:
        self.from_status = from_status
        self.to_status = to_status
        message = f"Illegal order transition {from_status} -> {to_status}"
        super().__init__(f"{message}: {why}" if why else message)


class ReturnWindowClosed(InvalidTransition):
    """ORD-9: delivered → refunded more than 7 days after delivery."""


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


def can_transition(from_status: str, to_status: str) -> bool:
    return to_status in _ALLOWED.get(from_status, frozenset())


def _transition(order: Order, to_status: str, *, actor: str, reason: str) -> None:
    """Move a LOCKED order to `to_status`, record it (ORD-6) and queue its email (NTF-1).

    Raises InvalidTransition (and changes nothing) unless ORD-5 allows the move.
    """
    if not can_transition(order.status, to_status):
        raise InvalidTransition(order.status, to_status)
    from_status = order.status
    order.status = to_status
    order.save(update_fields=["status", "updated_at"])
    _record(order, from_status=from_status, actor=actor, reason=reason)
    template = _EMAILS.get(to_status)
    if template is not None:
        _email(order, template, from_status=from_status)


def order_url(number: str) -> str:
    """The order's page for whoever holds the link (guests included, ORD-8): absolute URL."""
    path = reverse("order_pages:link", args=[links.make_token(number)])
    return f"{settings.SITE_URL.rstrip('/')}{path}"


def _email(order: Order, template: str, *, from_status: str) -> None:
    """Queue `template` for the order's contact email; sent by Celery after commit (NTF-2).

    The context is plain JSON (it travels through the broker): numbers, strings, lists.
    """
    lines = [
        {
            "product_name": item.product_name,
            "sku": item.sku,
            "quantity": item.quantity,
            "line_total_paisa": item.line_total_paisa,
        }
        for item in order.items.order_by("pk")
    ]
    context: dict[str, Any] = {
        "number": order.number,
        "name": str((order.shipping_address or {}).get("name", "")),
        "payment_method": order.payment_method,
        "lines": lines,
        "subtotal_paisa": order.subtotal_paisa,
        "shipping_paisa": order.shipping_paisa,
        "total_paisa": order.total_paisa,
        "url": order_url(order.number),
        # order_cancelled: the customer paid online, so the money is being refunded (PAY-8).
        "refund": (
            order.payment_method == Order.PaymentMethod.ONLINE and from_status in _PAID_STATES
        ),
    }
    notifications.send_email(to=order.contact_email, template=template, context=context)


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
    _email(order, "order_placed", from_status="")
    # The link between an order and its request: the line carries the request and trace IDs, so
    # searching the logs for an order number leads to its trace. After commit, so an order that
    # was rolled back is never reported. No customer data in logs.
    placed = {"order_number": order.number, "payment_method": order.payment_method}
    transaction.on_commit(lambda: logger.info("order placed", extra=placed))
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
def pack_order(*, order_id: int, actor: str) -> None:
    """paid | confirmed → packed (staff). Raises InvalidTransition from any other status."""
    _transition(_locked(order_id), S.PACKED, actor=actor, reason="packed")


@transaction.atomic
def ship_order(*, order_id: int, actor: str) -> None:
    """packed → shipped (staff); emails the customer."""
    _transition(_locked(order_id), S.SHIPPED, actor=actor, reason="handed to the courier")


@transaction.atomic
def deliver_order(*, order_id: int, actor: str) -> None:
    """shipped → delivered (staff). Starts the 7-day return window (ORD-9).

    A COD order's cash is recorded by payments.services.deliver_order, which calls this.
    """
    _transition(_locked(order_id), S.DELIVERED, actor=actor, reason="delivered")


@transaction.atomic
def cancel_order(*, order_id: int, actor: str, reason: str, by: Actor) -> str:
    """Cancel an order (ORD-5) and put its stock back. Returns the status it was cancelled from.

    Customers may cancel only while it awaits payment or confirmation (ORD-8); staff may also
    cancel paid, confirmed and packed orders. Reserved stock is released; stock already committed
    (paid / confirmed) is restocked. Refunds and closing Payments are done by
    payments.services.cancel_order, which calls this.
    """
    order = _locked(order_id)
    from_status = order.status
    if by == "customer" and from_status not in CUSTOMER_CANCELLABLE:
        raise InvalidTransition(from_status, S.CANCELLED, "only staff can cancel now")
    _transition(order, S.CANCELLED, actor=actor, reason=reason)
    if from_status in _COMMITTED_STOCK:
        inventory_services.restock(order_id=order.pk)
    else:
        inventory_services.release(order_id=order.pk)
    return from_status


@transaction.atomic
def refund_return(*, order_id: int, actor: str, reason: str, now: datetime | None = None) -> None:
    """delivered → refunded (staff), only within 7 days of delivery (ORD-9).

    Stock isn't put back: staff inspect returned goods and re-add them with a stock adjustment
    (INV-4). The money is refunded by payments.services.refund_return, which calls this.
    """
    order = _locked(order_id)
    if order.status == S.DELIVERED:
        delivered = selectors.delivered_at(order.pk)
        if delivered is None or (now or timezone.now()) > delivered + RETURN_WINDOW:
            raise ReturnWindowClosed(order.status, S.REFUNDED, "the 7-day return window is over")
    _transition(order, S.REFUNDED, actor=actor, reason=reason)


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


@transaction.atomic
def add_note(*, order_id: int, author: str, text: str) -> OrderNote:
    """ADM-2: an internal staff note. Notes are never edited or deleted."""
    text = text.strip()
    if not text:
        raise ValueError("A note needs some text")
    order = Order.objects.get(pk=order_id)
    return OrderNote.objects.create(order=order, author=author, text=text[:NOTE_MAX_LENGTH])


@transaction.atomic
def resolve_review(*, order_id: int, actor: str, note: str) -> bool:
    """Clear the review flag (PAY-6 and friends) once staff have dealt with it.

    The note (required) says what was done, e.g. "refunded ৳120 by hand in the SSLCommerz
    panel"; it's stored as an order note together with the reason the order was flagged.
    Returns False and changes nothing if the order isn't flagged (e.g. two staff at once).
    """
    note = note.strip()
    if not note:
        raise ValueError("Say what was done to resolve it")
    order = _locked(order_id)
    if not order.needs_review:
        return False
    flagged_for = order.review_reason or "no reason recorded"
    order.needs_review = False
    order.review_reason = ""
    order.save(update_fields=["needs_review", "review_reason", "updated_at"])
    OrderNote.objects.create(
        order=order,
        author=actor,
        text=f"Review resolved. Flagged for: {flagged_for}. Resolution: {note}"[:NOTE_MAX_LENGTH],
    )
    return True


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
