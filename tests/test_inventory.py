"""inventory.services: the only code that changes stock (INV-1 … INV-4).

The parallel-checkout concurrency tests are in test_concurrency.py.
"""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.catalog.models import Variant
from apps.inventory import selectors, services
from apps.inventory.models import StockAdjustment, StockReservation
from tests import factories as f

pytestmark = pytest.mark.django_db


def _stock(variant: Variant) -> int:
    variant.refresh_from_db()
    return variant.stock


class TestReserve:
    def test_takes_stock_and_creates_active_reservations(self) -> None:
        order = f.OrderFactory.create()
        a, b = f.VariantFactory.create(stock=5), f.VariantFactory.create(stock=2)
        expires = timezone.now() + timedelta(minutes=15)

        services.reserve(order_id=order.pk, lines=[(a.pk, 3), (b.pk, 2)], expires_at=expires)

        assert (_stock(a), _stock(b)) == (2, 0)
        reservations = StockReservation.objects.filter(order=order)
        assert {(r.variant_id, r.quantity, r.status) for r in reservations} == {
            (a.pk, 3, "active"),
            (b.pk, 2, "active"),
        }

    def test_one_short_line_reserves_nothing_and_names_every_failure(self) -> None:
        order = f.OrderFactory.create()
        ok = f.VariantFactory.create(stock=5)
        short1, short2 = f.VariantFactory.create(stock=1), f.VariantFactory.create(stock=0)

        with pytest.raises(services.InsufficientStock) as exc:
            services.reserve(
                order_id=order.pk,
                lines=[(ok.pk, 1), (short1.pk, 2), (short2.pk, 1)],
                expires_at=timezone.now(),
            )

        assert sorted(exc.value.variant_ids) == sorted([short1.pk, short2.pk])
        assert (_stock(ok), _stock(short1), _stock(short2)) == (5, 1, 0)
        assert not StockReservation.objects.exists()

    def test_exact_remaining_stock_can_be_reserved(self) -> None:
        variant = f.VariantFactory.create(stock=3)

        services.reserve(
            order_id=f.OrderFactory.create().pk, lines=[(variant.pk, 3)], expires_at=timezone.now()
        )

        assert _stock(variant) == 0

    def test_rejects_non_positive_quantities(self) -> None:
        variant = f.VariantFactory.create(stock=3)
        order = f.OrderFactory.create()
        with pytest.raises(ValueError):
            services.reserve(order_id=order.pk, lines=[(variant.pk, 0)], expires_at=timezone.now())


class TestCommit:
    def test_marks_active_reservations_committed_without_touching_stock(self) -> None:
        variant = f.VariantFactory.create(stock=4)
        order = f.OrderFactory.create()
        services.reserve(order_id=order.pk, lines=[(variant.pk, 1)], expires_at=timezone.now())

        assert services.commit(order_id=order.pk) == 1

        assert StockReservation.objects.get(order=order).status == "committed"
        assert _stock(variant) == 3
        assert services.commit(order_id=order.pk) == 0  # idempotent


class TestRelease:
    def test_gives_stock_back_and_marks_released(self) -> None:
        a, b = f.VariantFactory.create(stock=5), f.VariantFactory.create(stock=2)
        order = f.OrderFactory.create()
        services.reserve(order_id=order.pk, lines=[(a.pk, 3), (b.pk, 2)], expires_at=timezone.now())

        assert services.release(order_id=order.pk) == 5

        assert (_stock(a), _stock(b)) == (5, 2)
        assert set(StockReservation.objects.values_list("status", flat=True)) == {"released"}

    def test_second_release_changes_nothing(self) -> None:
        variant = f.VariantFactory.create(stock=3)
        order = f.OrderFactory.create()
        services.reserve(order_id=order.pk, lines=[(variant.pk, 2)], expires_at=timezone.now())
        services.release(order_id=order.pk)

        assert services.release(order_id=order.pk) == 0
        assert _stock(variant) == 3

    def test_committed_stock_is_never_given_back(self) -> None:
        variant = f.VariantFactory.create(stock=3)
        order = f.OrderFactory.create()
        services.reserve(order_id=order.pk, lines=[(variant.pk, 2)], expires_at=timezone.now())
        services.commit(order_id=order.pk)

        assert services.release(order_id=order.pk) == 0
        assert _stock(variant) == 1
        assert StockReservation.objects.get().status == "committed"

    def test_only_that_orders_reservations_are_released(self) -> None:
        variant = f.VariantFactory.create(stock=4)
        mine, theirs = f.OrderFactory.create(), f.OrderFactory.create()
        for order in (mine, theirs):
            services.reserve(order_id=order.pk, lines=[(variant.pk, 2)], expires_at=timezone.now())

        services.release(order_id=mine.pk)

        assert _stock(variant) == 2
        assert StockReservation.objects.get(order=theirs).status == "active"


class TestExpirySelectors:
    def test_finds_orders_with_timed_out_active_reservations_only(self) -> None:
        now = timezone.now()
        variant = f.VariantFactory.create(stock=10)
        due, later, done = (f.OrderFactory.create() for _ in range(3))
        services.reserve(order_id=due.pk, lines=[(variant.pk, 1)], expires_at=now)
        services.reserve(
            order_id=later.pk, lines=[(variant.pk, 1)], expires_at=now + timedelta(seconds=1)
        )
        services.reserve(order_id=done.pk, lines=[(variant.pk, 1)], expires_at=now)
        services.commit(order_id=done.pk)

        assert selectors.expired_order_ids(now) == [due.pk]
        assert selectors.reservation_expired(order_id=due.pk, now=now)
        assert not selectors.reservation_expired(order_id=later.pk, now=now)
        assert not selectors.reservation_expired(order_id=done.pk, now=now)

    def test_an_order_with_several_lines_is_listed_once(self) -> None:
        now = timezone.now()
        a, b = f.VariantFactory.create(), f.VariantFactory.create()
        order = f.OrderFactory.create()
        services.reserve(order_id=order.pk, lines=[(a.pk, 1), (b.pk, 1)], expires_at=now)

        assert selectors.expired_order_ids(now) == [order.pk]


class TestAdjustStock:
    def test_adds_stock_and_logs_it(self) -> None:
        variant = f.VariantFactory.create(stock=0)

        services.adjust_stock(variant_id=variant.pk, delta=5, reason="restock", actor="staff@x")

        assert _stock(variant) == 5
        log = StockAdjustment.objects.get(variant=variant)
        assert (log.delta, log.reason, log.actor) == (5, "restock", "staff@x")

    def test_removing_more_than_available_fails_and_logs_nothing(self) -> None:
        variant = f.VariantFactory.create(stock=2)

        with pytest.raises(services.InsufficientStock):
            services.adjust_stock(variant_id=variant.pk, delta=-3, reason="damaged", actor="s")

        assert _stock(variant) == 2
        assert not StockAdjustment.objects.exists()

    def test_zero_delta_is_rejected(self) -> None:
        variant = f.VariantFactory.create()
        with pytest.raises(ValueError):
            services.adjust_stock(variant_id=variant.pk, delta=0, reason="x", actor="s")

    @pytest.mark.parametrize("delta", [1, -1])
    def test_unknown_variant_is_rejected(self, delta: int) -> None:
        with pytest.raises(Variant.DoesNotExist):
            services.adjust_stock(variant_id=999_999, delta=delta, reason="x", actor="s")


class TestRestock:
    def test_gives_committed_stock_back_once(self) -> None:
        order = f.OrderFactory.create(status="paid")
        variant = f.VariantFactory.create(stock=4)
        f.StockReservationFactory.create(
            order=order, variant=variant, quantity=3, status=StockReservation.Status.COMMITTED
        )

        assert services.restock(order_id=order.pk) == 3
        assert services.restock(order_id=order.pk) == 0

        assert _stock(variant) == 7
        assert StockReservation.objects.get().status == StockReservation.Status.RELEASED

    def test_leaves_active_reservations_alone(self) -> None:
        order = f.OrderFactory.create()
        variant = f.VariantFactory.create(stock=4)
        f.StockReservationFactory.create(order=order, variant=variant, quantity=2)

        assert services.restock(order_id=order.pk) == 0

        assert _stock(variant) == 4
        assert StockReservation.objects.get().status == StockReservation.Status.ACTIVE
