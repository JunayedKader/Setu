"""Read queries for the staff pages. They combine other apps' selectors; no tables of their own
except the action log."""

from dataclasses import dataclass
from datetime import date, datetime

from django.utils import timezone

from apps.catalog import selectors as catalog_selectors
from apps.orders import selectors as orders_selectors
from apps.orders import services as orders_services

TOP_PRODUCTS = 10  # ADM-3


@dataclass(frozen=True)
class TopProduct:
    name: str
    units: int
    sales_paisa: int  # goods only (line totals)


@dataclass(frozen=True)
class SalesReport:
    start: date
    end: date
    days: list[orders_selectors.SalesDay]
    order_count: int
    revenue_paisa: int
    top_products: list[TopProduct]


def sales_report(start: date, end: date) -> SalesReport:
    """ADM-3: order count, revenue and the top 10 products (by units sold) for a date range.

    Variants are grouped under their product, named as the catalog names it now. A variant the
    catalog no longer knows keeps the name on its order lines.
    """
    totals = orders_selectors.sales_totals(start, end)
    products = catalog_selectors.products_for_variants(v.variant_id for v in totals.variants)
    grouped: dict[tuple[str, int], TopProduct] = {}
    for v in totals.variants:
        product = products.get(v.variant_id)
        key = ("product", product.id) if product else ("variant", v.variant_id)
        so_far = grouped.get(key) or TopProduct(
            name=product.name if product else v.product_name, units=0, sales_paisa=0
        )
        grouped[key] = TopProduct(
            name=so_far.name,
            units=so_far.units + v.units,
            sales_paisa=so_far.sales_paisa + v.sales_paisa,
        )
    ranked = sorted(grouped.values(), key=lambda p: (-p.units, -p.sales_paisa, p.name))
    return SalesReport(
        start=start,
        end=end,
        days=totals.days,
        order_count=totals.order_count,
        revenue_paisa=totals.revenue_paisa,
        top_products=ranked[:TOP_PRODUCTS],
    )


def return_window_ends(order_id: int) -> datetime | None:
    """When a delivered order stops being refundable (ORD-9); None if it was never delivered."""
    delivered = orders_selectors.delivered_at(order_id)
    return delivered + orders_services.RETURN_WINDOW if delivered else None


def return_window_open(order_id: int, now: datetime | None = None) -> bool:
    ends = return_window_ends(order_id)
    return ends is not None and (now or timezone.now()) <= ends
