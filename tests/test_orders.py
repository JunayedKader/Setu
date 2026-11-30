"""orders.services: placing orders (ORD-2, ORD-3, ORD-4), shipping (SHP-1/2), mark_paid."""

import re

import pytest

from apps.inventory.models import StockReservation
from apps.orders import services
from apps.orders.models import Order
from tests import factories as f

pytestmark = pytest.mark.django_db

CONTACT = services.Contact(email="guest@example.com", phone="01711000000")
ADDRESS = {"name": "Rahim", "address_line": "Road 1", "area": "Mirpur", "district": "Dhaka"}


def _place(lines: list[tuple[int, int]], zone: services.Zone = "dhaka") -> Order:
    return services.place_order(lines=lines, contact=CONTACT, shipping_address=ADDRESS, zone=zone)


class TestShipping:
    @pytest.mark.parametrize(
        ("zone", "subtotal", "expected"),
        [
            ("dhaka", 100_000, 6_000),
            ("outside", 100_000, 12_000),
            ("dhaka", 299_999, 6_000),
            ("outside", 300_000, 0),  # free from ৳3,000
        ],
    )
    def test_flat_rate_by_zone_free_from_3000(
        self, zone: services.Zone, subtotal: int, expected: int
    ) -> None:
        assert services.shipping_for(zone, subtotal) == expected


class TestPlaceOrder:
    def test_creates_pending_order_with_snapshots_and_reserves_stock(self) -> None:
        variant = f.VariantFactory.create(price_paisa=125_000, stock=5, product__name="Phone")

        order = _place([(variant.pk, 2)])

        assert order.status == Order.Status.PENDING_PAYMENT
        assert (order.subtotal_paisa, order.shipping_paisa, order.total_paisa) == (
            250_000,
            6_000,
            256_000,
        )
        item = order.items.get()
        assert (item.product_name, item.sku, item.unit_price_paisa, item.quantity) == (
            "Phone",
            variant.sku,
            125_000,
            2,
        )
        assert order.status_events.get().to_status == Order.Status.PENDING_PAYMENT
        assert StockReservation.objects.get(order=order).quantity == 2
        variant.refresh_from_db()
        assert variant.stock == 3

    def test_snapshot_survives_catalog_changes(self) -> None:
        variant = f.VariantFactory.create(price_paisa=125_000, product__name="Phone")
        order = _place([(variant.pk, 1)])

        variant.price_paisa = 999_900
        variant.save()
        variant.product.name = "Renamed"
        variant.product.save()

        item = order.items.get()
        assert (item.product_name, item.unit_price_paisa) == ("Phone", 125_000)

    def test_duplicate_lines_are_merged(self) -> None:
        variant = f.VariantFactory.create(stock=5)

        order = _place([(variant.pk, 1), (variant.pk, 2)])

        assert order.items.get().quantity == 3

    def test_out_of_stock_creates_no_order(self) -> None:
        ok, short = f.VariantFactory.create(stock=5), f.VariantFactory.create(stock=1)

        with pytest.raises(services.LinesUnavailable) as exc:
            _place([(ok.pk, 1), (short.pk, 2)])

        assert exc.value.variant_ids == [short.pk]
        assert not Order.objects.exists()
        ok.refresh_from_db()
        assert ok.stock == 5

    def test_inactive_product_cannot_be_ordered(self) -> None:
        variant = f.VariantFactory.create(product__is_active=False)

        with pytest.raises(services.LinesUnavailable):
            _place([(variant.pk, 1)])

    def test_order_numbers_follow_the_format_and_are_unique(self) -> None:
        variant = f.VariantFactory.create(stock=10)

        numbers = [_place([(variant.pk, 1)]).number for _ in range(3)]

        assert all(re.fullmatch(r"SETU-\d{4}-\d{6}", n) for n in numbers)
        assert len(set(numbers)) == 3


class TestMarkPaid:
    def test_pending_order_becomes_paid_and_stock_is_committed(self) -> None:
        variant = f.VariantFactory.create(stock=5)
        order = _place([(variant.pk, 1)])

        assert services.mark_paid(order_id=order.pk, actor="system:test", reason="verified")

        order.refresh_from_db()
        assert order.status == Order.Status.PAID
        assert StockReservation.objects.get(order=order).status == "committed"
        event = order.status_events.last()
        assert event is not None
        assert (event.from_status, event.to_status, event.actor) == (
            "pending_payment",
            "paid",
            "system:test",
        )

    def test_second_call_changes_nothing(self) -> None:
        order = _place([(f.VariantFactory.create().pk, 1)])
        services.mark_paid(order_id=order.pk, actor="a", reason="r")

        assert services.mark_paid(order_id=order.pk, actor="a", reason="r") is False
        assert order.status_events.count() == 2

    def test_illegal_transition_raises(self) -> None:
        order = f.OrderFactory.create(status=Order.Status.EXPIRED)

        with pytest.raises(services.InvalidTransition):
            services.mark_paid(order_id=order.pk, actor="a", reason="r")
