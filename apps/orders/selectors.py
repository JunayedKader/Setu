"""Read queries for this context.

Other apps read through these functions; they never touch this app's models directly.
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from django.db.models import Count, F, Max, Prefetch, Q, QuerySet, Sum, prefetch_related_objects
from django.db.models.functions import TruncDate
from django.utils import timezone

from apps.orders.models import Order, OrderItem, OrderNote, OrderStatusEvent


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


def delivered_at(order_id: int) -> datetime | None:
    """When the order was (last) marked delivered, from its status history (ORD-9)."""
    return (
        OrderStatusEvent.objects.filter(order_id=order_id, to_status=Order.Status.DELIVERED)
        .order_by("-created_at", "-pk")
        .values_list("created_at", flat=True)
        .first()
    )


# ---------------------------------------------------------------------------- customer pages
def customer_orders(user_id: int) -> QuerySet[Order]:
    """ORD-7: a customer's orders, newest first (the list page paginates it)."""
    return Order.objects.filter(user_id=user_id).order_by("-created_at", "-pk")


def order_page(number: str) -> Order | None:
    """One order with its lines and status history (ORD-6, ORD-7), in a fixed number of queries.

    The caller decides who may see it (the owner, or whoever holds its signed link).
    """
    items = Prefetch("items", queryset=OrderItem.objects.order_by("pk"))
    events = Prefetch(
        "status_events", queryset=OrderStatusEvent.objects.order_by("created_at", "pk")
    )
    return Order.objects.filter(number=number).prefetch_related(items, events).first()


def reorder_lines(order_id: int) -> list[tuple[int, int]]:
    """(variant_id, quantity) of each line, for reorder (ORD-7)."""
    return list(
        OrderItem.objects.filter(order_id=order_id)
        .order_by("pk")
        .values_list("variant_id", "quantity")
    )


# ---------------------------------------------------------------------------- staff (ADM-2)
# The status and payment-method choices, for other apps' forms and labels.
OrderStatus = Order.Status
PaymentMethod = Order.PaymentMethod


@dataclass(frozen=True)
class StaffOrderFilters:
    status: str = ""
    payment_method: str = ""
    needs_review: bool = False
    query: str = ""  # order number, contact email or phone (substring)


def staff_orders(filters: StaffOrderFilters) -> QuerySet[Order]:
    """The fulfilment list, newest first. The staff app renders these rows read-only."""
    orders = Order.objects.order_by("-created_at", "-pk")
    if filters.status:
        orders = orders.filter(status=filters.status)
    if filters.payment_method:
        orders = orders.filter(payment_method=filters.payment_method)
    if filters.needs_review:
        orders = orders.filter(needs_review=True)
    if query := filters.query.strip():
        orders = orders.filter(
            Q(number__icontains=query)
            | Q(contact_email__icontains=query)
            | Q(contact_phone__icontains=query)
        )
    return orders


def staff_order(number: str) -> Order | None:
    """One order with lines, status history and staff notes, in a fixed number of queries."""
    notes = Prefetch("notes", queryset=OrderNote.objects.order_by("created_at", "pk"))
    order = order_page(number)
    if order is None:
        return None
    prefetch_related_objects([order], notes)
    return order


def review_count() -> int:
    """How many orders are flagged for staff review (shown on the fulfilment list)."""
    return Order.objects.filter(needs_review=True).count()


def order_counts_by_payment_method() -> dict[str, int]:
    """Every order ever placed, by payment method (the `setu_orders_created_total` metric).

    Orders are never deleted, so the count only grows, as a Prometheus counter must.
    """
    rows = Order.objects.values("payment_method").annotate(n=Count("pk")).order_by()
    counts = {method: 0 for method in Order.PaymentMethod.values}
    for row in rows:
        counts[row["payment_method"]] = row["n"]
    return counts


# ---------------------------------------------------------------------------- sales (ADM-3)
# Owner decision (2026-12-01): a sale is an order whose money is taken or committed: paid
# online, or a confirmed COD order, and every later step up to delivery. Pending, expired,
# cancelled and refunded orders don't count.
SALE_STATUSES = (
    Order.Status.PAID,
    Order.Status.CONFIRMED,
    Order.Status.PACKED,
    Order.Status.SHIPPED,
    Order.Status.DELIVERED,
)


@dataclass(frozen=True)
class SalesDay:
    day: date
    orders: int
    revenue_paisa: int


@dataclass(frozen=True)
class VariantSales:
    variant_id: int
    product_name: str  # the snapshot on the order line (catalog names may have changed since)
    units: int
    sales_paisa: int


@dataclass(frozen=True)
class SalesTotals:
    days: list[SalesDay]  # every day in the range, including days with no sales
    order_count: int
    revenue_paisa: int
    variants: list[VariantSales]  # goods sold, per variant (the report groups them by product)


def _local_midnight(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=timezone.get_default_timezone())


def sales_totals(start: date, end: date) -> SalesTotals:
    """Sales of orders placed from `start` to `end` inclusive, by Asia/Dhaka date (ADM-3).

    Revenue is the order total including delivery (owner decision). Per-variant sales are the
    line totals (goods only).
    """
    orders = Order.objects.filter(
        status__in=SALE_STATUSES,
        created_at__gte=_local_midnight(start),
        created_at__lt=_local_midnight(end + timedelta(days=1)),
    )
    per_day = {
        row["day"]: row
        for row in orders.annotate(
            day=TruncDate("created_at", tzinfo=timezone.get_default_timezone())
        )
        .values("day")
        .annotate(orders=Count("pk"), revenue=Sum("total_paisa"))
    }
    days = []
    day = start
    while day <= end:
        row = per_day.get(day)
        days.append(
            SalesDay(
                day=day,
                orders=row["orders"] if row else 0,
                revenue_paisa=row["revenue"] if row else 0,
            )
        )
        day += timedelta(days=1)
    variants = [
        VariantSales(
            variant_id=row["variant_id"],
            product_name=row["name"],
            units=row["units"],
            sales_paisa=row["sales"],
        )
        for row in OrderItem.objects.filter(order__in=orders)
        .values("variant_id")
        .annotate(
            name=Max("product_name"),
            units=Sum("quantity"),
            sales=Sum(F("unit_price_paisa") * F("quantity")),
        )
        .order_by("variant_id")
    ]
    return SalesTotals(
        days=days,
        order_count=sum(d.orders for d in days),
        revenue_paisa=sum(d.revenue_paisa for d in days),
        variants=variants,
    )
