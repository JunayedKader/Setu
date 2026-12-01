"""ADM-3: the daily sales report matches a known set of orders (PLAN Phase 9 "done when")."""

from datetime import UTC, date, datetime, timedelta

import pytest
from django.test import Client
from django.utils import timezone

from apps.accounts.models import User
from apps.catalog.models import Variant
from apps.orders.models import Order
from apps.staff import selectors
from tests import factories as f

pytestmark = pytest.mark.django_db

S = Order.Status
NOV = date(2026, 11, 2), date(2026, 11, 4)


def _utc(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=UTC)


def _order(
    status: str,
    at: datetime,
    lines: list[tuple[Variant, int]],
    *,
    shipping: int = 6_000,
    name: str | None = None,
) -> Order:
    subtotal = sum(v.price_paisa * q for v, q in lines)
    order = f.OrderFactory.create(status=status, subtotal_paisa=subtotal, shipping_paisa=shipping)
    for variant, qty in lines:
        f.OrderItemFactory.create(
            order=order,
            variant=variant,
            quantity=qty,
            **({"product_name": name} if name else {}),
        )
    Order.objects.filter(pk=order.pk).update(created_at=at)  # auto_now_add can't be set directly
    return order


@pytest.fixture
def catalog() -> dict[str, Variant]:
    shirt = f.ProductFactory.create(name="Cotton Shirt")
    return {
        "shirt_m": f.VariantFactory.create(product=shirt, price_paisa=100_000),
        "shirt_l": f.VariantFactory.create(product=shirt, price_paisa=100_000),
        "mug": f.VariantFactory.create(product__name="Clay Mug", price_paisa=50_000),
    }


@pytest.fixture
def sales(catalog: dict[str, Variant]) -> None:
    """Asia/Dhaka is UTC+6, so 18:00 UTC is already the next day in Dhaka."""
    shirt_m, shirt_l, mug = catalog["shirt_m"], catalog["shirt_l"], catalog["mug"]
    # Counted
    _order(S.PAID, _utc(2, 4), [(shirt_m, 2)])  # 2 Nov 10:00 → ৳2,000 + ৳60
    _order(
        S.DELIVERED, _utc(2, 17, 30), [(shirt_l, 1), (mug, 4)], shipping=0
    )  # 2 Nov 23:30 → ৳3,000
    _order(S.CONFIRMED, _utc(3, 18, 30), [(mug, 1)], shipping=12_000)  # 4 Nov 00:30 → ৳500 + ৳120
    # Not sales: never paid, ended, or money returned
    for status in (S.PENDING_PAYMENT, S.PENDING_CONFIRMATION, S.EXPIRED, S.CANCELLED, S.REFUNDED):
        _order(status, _utc(3, 6), [(mug, 10), (shirt_m, 10)])
    # Outside the range in Dhaka time
    _order(S.PAID, _utc(1, 17, 59), [(mug, 9)])  # 1 Nov 23:59
    _order(S.PAID, _utc(4, 18, 0), [(mug, 9)])  # 5 Nov 00:00


class TestSalesReport:
    def test_totals_by_day_in_dhaka(self, sales: None) -> None:
        report = selectors.sales_report(*NOV)

        assert [(d.day, d.orders, d.revenue_paisa) for d in report.days] == [
            (date(2026, 11, 2), 2, 506_000),
            (date(2026, 11, 3), 0, 0),  # days without sales are listed too
            (date(2026, 11, 4), 1, 62_000),
        ]
        assert report.order_count == 3
        assert report.revenue_paisa == 568_000  # order totals, delivery included

    def test_top_products_by_units_with_variants_grouped(self, sales: None) -> None:
        report = selectors.sales_report(*NOV)

        assert [(p.name, p.units, p.sales_paisa) for p in report.top_products] == [
            ("Clay Mug", 5, 250_000),
            ("Cotton Shirt", 3, 300_000),  # sizes M and L together
        ]

    def test_only_the_top_10_ties_by_sales(self, catalog: dict[str, Variant]) -> None:
        variants = [
            f.VariantFactory.create(product__name=f"P{i:02d}", price_paisa=1_000 * (i + 1))
            for i in range(12)
        ]
        _order(S.PAID, _utc(2, 6), [(v, 2) for v in variants])

        top = selectors.sales_report(*NOV).top_products

        assert len(top) == 10
        assert [p.name for p in top] == [f"P{i:02d}" for i in range(11, 1, -1)]  # same units

    def test_uses_the_current_product_name(self, catalog: dict[str, Variant]) -> None:
        _order(S.PAID, _utc(2, 6), [(catalog["mug"], 1)], name="Old Mug Name")

        assert [p.name for p in selectors.sales_report(*NOV).top_products] == ["Clay Mug"]

    def test_an_empty_range(self) -> None:
        report = selectors.sales_report(date(2026, 1, 1), date(2026, 1, 1))

        assert (report.order_count, report.revenue_paisa, report.top_products) == (0, 0, [])
        assert len(report.days) == 1


class TestSalesReportPage:
    @pytest.fixture
    def staff(self, client: Client) -> Client:
        client.force_login(f.UserFactory.create(role=User.Role.STAFF))
        return client

    def test_shows_the_numbers(self, staff: Client, sales: None) -> None:
        body = staff.get("/staff/reports/sales/?start=2026-11-02&end=2026-11-04").content.decode()

        assert "data-order-count>3<" in body
        assert "data-revenue>৳5,680<" in body
        assert body.index("Clay Mug") < body.index("Cotton Shirt")
        assert "Mon 2 Nov 2026" in body

    def test_defaults_to_the_last_7_days(self, staff: Client) -> None:
        report = staff.get("/staff/reports/sales/").context["report"]

        today = timezone.localdate()
        assert (report.start, report.end) == (today - timedelta(days=6), today)

    @pytest.mark.parametrize(
        ("query", "error"),
        [
            ("start=2026-11-04&end=2026-11-02", "on or after the start date"),
            ("start=2025-01-01&end=2026-11-02", "at most 366 days"),
            ("start=nonsense&end=2026-11-02", "Enter a valid date"),
        ],
    )
    def test_bad_ranges_are_explained(self, staff: Client, query: str, error: str) -> None:
        response = staff.get(f"/staff/reports/sales/?{query}")

        assert response.status_code == 400
        assert error in response.content.decode()
        assert response.context["report"] is None

    def test_no_sales_says_so(self, staff: Client) -> None:
        body = staff.get("/staff/reports/sales/?start=2026-01-01&end=2026-01-02").content.decode()

        assert "No sales in these dates" in body
