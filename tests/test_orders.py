"""orders.services: placing orders (ORD-2, ORD-3, ORD-4), shipping (SHP-1/2), payment methods and
the COD limit (PAY-10), mark_paid, confirm_cod, and the expiry job (INV-2, INV-5)."""

import re
from datetime import datetime, timedelta

import pytest
from django.conf import settings
from django.utils import timezone
from pytest_django import DjangoCaptureOnCommitCallbacks

from apps.inventory.models import StockReservation
from apps.orders import services, tasks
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

    def test_logs_the_order_number_after_commit(
        self,
        caplog: pytest.LogCaptureFixture,
        django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
    ) -> None:
        variant = f.VariantFactory.create()

        with (
            caplog.at_level("INFO", logger="apps.orders.services"),
            django_capture_on_commit_callbacks(execute=True),
        ):
            order = _place([(variant.pk, 1)])
            # Not yet: a rollback from here on must not leave a line about a lost order.
            assert "order placed" not in caplog.messages

        (record,) = [r for r in caplog.records if r.getMessage() == "order placed"]
        assert vars(record)["order_number"] == order.number
        assert vars(record)["payment_method"] == "online"
        # The log says which order, never whose.
        logged = str(vars(record))
        assert CONTACT.email not in logged
        assert CONTACT.phone not in logged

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


def _cod(lines: list[tuple[int, int]], zone: services.Zone = "dhaka") -> Order:
    return services.place_order(
        lines=lines, contact=CONTACT, shipping_address=ADDRESS, zone=zone, payment_method="cod"
    )


def _reservation_ttl(order: Order) -> timedelta:
    return StockReservation.objects.get(order=order).expires_at - order.created_at


class TestQuote:
    def test_total_is_subtotal_plus_zone_shipping(self) -> None:
        price = services.quote(subtotal_paisa=100_000, zone="outside")
        assert (price.subtotal_paisa, price.shipping_paisa, price.total_paisa) == (
            100_000,
            12_000,
            112_000,
        )

    @pytest.mark.parametrize(
        ("total", "available"),
        [(1_000_000, True), (1_000_001, False), (6_000, True)],  # PAY-10: up to ৳10,000
    )
    def test_cod_up_to_10000(self, total: int, available: bool) -> None:
        assert services.cod_available(total) is available

    def test_cod_limit_applies_to_the_total(self) -> None:
        # Shipping is free from ৳3,000, so near the COD limit the subtotal is the total.
        assert services.quote(subtotal_paisa=1_000_000, zone="outside").cod_available
        assert not services.quote(subtotal_paisa=1_000_100, zone="outside").cod_available


class TestPaymentMethods:
    def test_online_order_holds_stock_for_15_minutes(self) -> None:
        order = _place([(f.VariantFactory.create().pk, 1)])

        assert order.payment_method == "online"
        assert order.status == Order.Status.PENDING_PAYMENT
        assert timedelta(minutes=14, seconds=59) < _reservation_ttl(order) <= timedelta(minutes=15)

    def test_cod_order_awaits_confirmation_and_holds_stock_for_24_hours(self) -> None:
        variant = f.VariantFactory.create(stock=3)
        order = _cod([(variant.pk, 2)])

        assert (order.payment_method, order.status) == ("cod", "pending_confirmation")
        assert order.status_events.get().to_status == "pending_confirmation"
        assert timedelta(hours=23, minutes=59) < _reservation_ttl(order) <= timedelta(hours=24)
        variant.refresh_from_db()
        assert variant.stock == 1

    def test_cod_exactly_at_the_limit_is_accepted(self) -> None:
        variant = f.VariantFactory.create(price_paisa=500_000, stock=5)
        assert _cod([(variant.pk, 2)]).total_paisa == 1_000_000  # free shipping

    def test_cod_above_the_limit_is_refused_and_creates_nothing(self) -> None:
        variant = f.VariantFactory.create(price_paisa=500_001, stock=5)

        with pytest.raises(services.CodNotAvailable):
            _cod([(variant.pk, 2)])

        assert not Order.objects.exists()
        variant.refresh_from_db()
        assert variant.stock == 5

    def test_unknown_payment_method_is_refused(self) -> None:
        with pytest.raises(ValueError):
            services.place_order(
                lines=[(f.VariantFactory.create().pk, 1)],
                contact=CONTACT,
                shipping_address=ADDRESS,
                zone="dhaka",
                payment_method="barter",
            )


class TestConfirmCod:
    def test_confirms_and_commits_stock(self) -> None:
        variant = f.VariantFactory.create(stock=3)
        order = _cod([(variant.pk, 1)])

        assert services.confirm_cod(order_id=order.pk, actor="staff@example.com")

        order.refresh_from_db()
        assert order.status == Order.Status.CONFIRMED
        assert StockReservation.objects.get(order=order).status == "committed"
        event = order.status_events.last()
        assert event is not None
        assert (event.from_status, event.to_status, event.actor) == (
            "pending_confirmation",
            "confirmed",
            "staff@example.com",
        )
        variant.refresh_from_db()
        assert variant.stock == 2

    def test_second_confirmation_changes_nothing(self) -> None:
        order = _cod([(f.VariantFactory.create().pk, 1)])
        services.confirm_cod(order_id=order.pk, actor="s")

        assert services.confirm_cod(order_id=order.pk, actor="s") is False
        assert order.status_events.count() == 2

    @pytest.mark.parametrize("status", [Order.Status.PENDING_PAYMENT, Order.Status.CANCELLED])
    def test_only_pending_cod_orders_can_be_confirmed(self, status: str) -> None:
        order = f.OrderFactory.create(status=status)

        with pytest.raises(services.InvalidTransition):
            services.confirm_cod(order_id=order.pk, actor="s")


class TestTransitions:
    @pytest.mark.parametrize(
        ("from_status", "to_status"),
        [
            (Order.Status.PENDING_PAYMENT, Order.Status.CONFIRMED),
            (Order.Status.PENDING_CONFIRMATION, Order.Status.PAID),
            (Order.Status.PENDING_CONFIRMATION, Order.Status.EXPIRED),
            (Order.Status.EXPIRED, Order.Status.PAID),
            (Order.Status.CANCELLED, Order.Status.CONFIRMED),
        ],
    )
    def test_illegal_transitions_raise(self, from_status: str, to_status: str) -> None:
        order = f.OrderFactory.create(status=from_status)

        with pytest.raises(services.InvalidTransition):
            services._transition(order, to_status, actor="a", reason="r")

        order.refresh_from_db()
        assert order.status == from_status
        assert not order.status_events.exists()


class TestExpiry:
    def test_unpaid_online_order_expires_after_15_minutes_and_releases_stock(self) -> None:
        variant = f.VariantFactory.create(stock=3)
        order = _place([(variant.pk, 2)])
        placed = order.created_at

        assert services.expire_stale_orders(now=placed + timedelta(minutes=14)) == 0
        assert services.expire_stale_orders(now=placed + timedelta(minutes=15, seconds=1)) == 1

        order.refresh_from_db()
        assert order.status == Order.Status.EXPIRED
        event = order.status_events.last()
        assert event is not None
        assert (event.from_status, event.to_status, event.actor) == (
            "pending_payment",
            "expired",
            "system:expiry",
        )
        assert StockReservation.objects.get(order=order).status == "released"
        variant.refresh_from_db()
        assert variant.stock == 3

    def test_unconfirmed_cod_order_is_cancelled_after_24_hours(self) -> None:
        variant = f.VariantFactory.create(stock=3)
        order = _cod([(variant.pk, 1)])
        placed = order.created_at

        assert services.expire_stale_orders(now=placed + timedelta(hours=23)) == 0
        assert services.expire_stale_orders(now=placed + timedelta(hours=24, seconds=1)) == 1

        order.refresh_from_db()
        assert order.status == Order.Status.CANCELLED
        event = order.status_events.last()
        assert event is not None
        assert (event.actor, event.reason) == ("system:expiry", "not confirmed within 24 hours")
        variant.refresh_from_db()
        assert variant.stock == 3

    def test_paid_and_confirmed_orders_are_left_alone(self) -> None:
        variant = f.VariantFactory.create(stock=5)
        paid, confirmed = _place([(variant.pk, 1)]), _cod([(variant.pk, 1)])
        services.mark_paid(order_id=paid.pk, actor="a", reason="r")
        services.confirm_cod(order_id=confirmed.pk, actor="s")

        assert services.expire_stale_orders(now=timezone.now() + timedelta(days=2)) == 0

        paid.refresh_from_db()
        confirmed.refresh_from_db()
        assert (paid.status, confirmed.status) == ("paid", "confirmed")
        variant.refresh_from_db()
        assert variant.stock == 3

    def test_running_twice_changes_nothing_the_second_time(self) -> None:
        variant = f.VariantFactory.create(stock=2)
        order = _place([(variant.pk, 1)])
        later = timezone.now() + timedelta(hours=1)
        services.expire_stale_orders(now=later)

        assert services.expire_stale_orders(now=later) == 0
        assert services.expire_order(order_id=order.pk, now=later) is False
        assert order.status_events.count() == 2
        variant.refresh_from_db()
        assert variant.stock == 2

    def test_an_order_whose_time_has_not_come_is_not_expired(self) -> None:
        order = _place([(f.VariantFactory.create().pk, 1)])

        assert services.expire_order(order_id=order.pk) is False
        order.refresh_from_db()
        assert order.status == Order.Status.PENDING_PAYMENT

    def test_a_late_payment_cannot_revive_an_expired_order(self) -> None:
        order = _place([(f.VariantFactory.create().pk, 1)])
        services.expire_stale_orders(now=timezone.now() + timedelta(hours=1))

        with pytest.raises(services.InvalidTransition):
            services.mark_paid(order_id=order.pk, actor="a", reason="r")

    def test_one_failing_order_does_not_stop_the_others(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        first, second = (_place([(f.VariantFactory.create().pk, 1)]) for _ in range(2))
        real = services.expire_order

        def flaky(*, order_id: int, now: datetime | None = None) -> bool:
            if order_id == first.pk:
                raise RuntimeError("boom")
            return real(order_id=order_id, now=now)

        monkeypatch.setattr(services, "expire_order", flaky)

        assert services.expire_stale_orders(now=timezone.now() + timedelta(hours=1)) == 1
        second.refresh_from_db()
        assert second.status == Order.Status.EXPIRED

    def test_beat_runs_the_job_every_minute(self) -> None:
        entry = settings.CELERY_BEAT_SCHEDULE["expire-reservations"]
        assert entry == {"task": "apps.orders.tasks.expire_reservations", "schedule": 60.0}
        assert tasks.expire_reservations.name == entry["task"]

    def test_the_task_runs_the_job(self) -> None:
        order = _place([(f.VariantFactory.create().pk, 1)])
        StockReservation.objects.filter(order=order).update(
            expires_at=timezone.now() - timedelta(seconds=1)
        )

        assert tasks.expire_reservations.delay().get() == 1
        order.refresh_from_db()
        assert order.status == Order.Status.EXPIRED


class TestCancelPaidOrder:
    def test_paid_to_cancelled_restocks_and_records(self) -> None:
        variant = f.VariantFactory.create(stock=5)
        order = _place([(variant.pk, 2)])
        services.mark_paid(order_id=order.pk, actor="system:webhook:fake", reason="paid")

        services.cancel_order(
            order_id=order.pk, actor="staff@example.com", reason="asked", by="staff"
        )

        order.refresh_from_db()
        variant.refresh_from_db()
        assert order.status == Order.Status.CANCELLED
        assert variant.stock == 5
        event = order.status_events.last()
        assert event is not None
        assert (event.from_status, event.actor, event.reason) == (
            "paid",
            "staff@example.com",
            "asked",
        )

    @pytest.mark.parametrize(
        "status",
        [
            Order.Status.SHIPPED,
            Order.Status.DELIVERED,
            Order.Status.EXPIRED,
            Order.Status.CANCELLED,
        ],
    )
    def test_not_from_shipped_or_final_states(self, status: str) -> None:
        order = f.OrderFactory.create(status=status)

        with pytest.raises(services.InvalidTransition):
            services.cancel_order(order_id=order.pk, actor="staff", reason="x", by="staff")


class TestFlagForReview:
    def test_sets_the_flag_and_keeps_every_reason(self) -> None:
        order = f.OrderFactory.create()

        services.flag_for_review(order_id=order.pk, reason="amount mismatch")
        services.flag_for_review(order_id=order.pk, reason="refund failed")
        services.flag_for_review(order_id=order.pk, reason="refund failed")

        order.refresh_from_db()
        assert order.needs_review
        assert order.review_reason == "amount mismatch; refund failed"
