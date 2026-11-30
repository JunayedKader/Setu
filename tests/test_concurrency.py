"""INV-1 / ORD-3 acceptance: real parallel transactions, not mocks.

Each worker thread gets its own Postgres connection (Django connections are per thread), and a
barrier releases them all at once, so their transactions really overlap in the database.
`transaction=True` makes pytest-django commit data instead of wrapping the test in one
transaction that the threads couldn't see.

Phase 5 "done when": `test_last_unit_has_exactly_one_buyer` passes 20 runs in a row (verified
with a shell loop; see PLAN.md).
"""

import threading
from collections.abc import Callable
from datetime import timedelta

import pytest
from django.db import connection
from django.utils import timezone

from apps.catalog.models import Variant
from apps.inventory import services as inventory_services
from apps.inventory.models import StockReservation
from apps.orders import services
from apps.orders.models import Order
from apps.payments import services as payment_services
from apps.payments.providers import fake
from tests import factories as f

pytestmark = pytest.mark.django_db(transaction=True)

CONTACT = services.Contact(email="guest@example.com", phone="01711000000")
ADDRESS = {"name": "Rahim", "address_line": "Road 1", "area": "Mirpur", "district": "Dhaka"}
BUYERS = 8


def _race(*jobs: Callable[[], object]) -> list[object]:
    """Run every job at the same moment, each in its own thread and DB connection.

    Returns each job's result, or the exception it raised, in job order.
    """
    barrier = threading.Barrier(len(jobs), timeout=10)
    results: list[object] = [None] * len(jobs)

    def run(i: int, job: Callable[[], object]) -> None:
        try:
            barrier.wait()
            results[i] = job()
        except Exception as exc:
            results[i] = exc
        finally:
            connection.close()  # this thread's connection; otherwise the DB can't be flushed

    threads = [threading.Thread(target=run, args=(i, job)) for i, job in enumerate(jobs)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
        assert not thread.is_alive(), "a worker hung (deadlock?)"
    return results


def _buy(lines: list[tuple[int, int]]) -> Callable[[], object]:
    return lambda: services.place_order(
        lines=lines, contact=CONTACT, shipping_address=ADDRESS, zone="dhaka"
    )


def _stock(variant: Variant) -> int:
    variant.refresh_from_db()
    return variant.stock


def test_last_unit_has_exactly_one_buyer() -> None:
    variant = f.VariantFactory.create(stock=1)

    results = _race(*(_buy([(variant.pk, 1)]) for _ in range(BUYERS)))

    winners = [r for r in results if isinstance(r, Order)]
    losers = [r for r in results if isinstance(r, services.LinesUnavailable)]
    assert len(winners) == 1, results
    assert len(losers) == BUYERS - 1, results
    assert all(loser.variant_ids == [variant.pk] for loser in losers)
    assert _stock(variant) == 0
    assert Order.objects.count() == 1
    assert StockReservation.objects.get().order_id == winners[0].pk


def test_overlapping_multi_line_orders_never_oversell_or_deadlock() -> None:
    # Buyers list the same two variants in opposite orders; reserve() locks rows in ID order,
    # so they queue instead of deadlocking.
    a, b = f.VariantFactory.create(stock=3), f.VariantFactory.create(stock=3)
    orders = [[(a.pk, 1), (b.pk, 1)], [(b.pk, 1), (a.pk, 1)]] * (BUYERS // 2)

    results = _race(*(_buy(lines) for lines in orders))

    assert sum(isinstance(r, Order) for r in results) == 3, results
    assert sum(isinstance(r, services.LinesUnavailable) for r in results) == BUYERS - 3, results
    assert (_stock(a), _stock(b)) == (0, 0)
    assert StockReservation.objects.count() == 6


def test_payment_and_expiry_racing_for_one_order_have_one_winner() -> None:
    variant = f.VariantFactory.create(stock=1)
    order = services.place_order(
        lines=[(variant.pk, 1)], contact=CONTACT, shipping_address=ADDRESS, zone="dhaka"
    )
    later = timezone.now() + timedelta(minutes=16)

    paid, expired = _race(
        lambda: services.mark_paid(order_id=order.pk, actor="system:webhook", reason="r"),
        lambda: services.expire_order(order_id=order.pk, now=later),
    )

    order.refresh_from_db()
    reservation = StockReservation.objects.get(order=order)
    if order.status == Order.Status.PAID:
        assert paid is True
        assert expired is False
        assert (reservation.status, _stock(variant)) == ("committed", 0)
    else:
        assert order.status == Order.Status.EXPIRED
        assert isinstance(paid, services.InvalidTransition)
        assert expired is True
        assert (reservation.status, _stock(variant)) == ("released", 1)


def test_customer_cancel_racing_the_payment_webhook_never_deadlocks() -> None:
    """ORD-8 vs PAY-3. Cancel locks payments then the order, like the webhook does, so they
    queue instead of deadlocking. Whoever goes first wins; a payment that lands on the
    cancelled order is refunded (late-payment rule)."""
    variant = f.VariantFactory.create(stock=1)
    order = services.place_order(
        lines=[(variant.pk, 1)], contact=CONTACT, shipping_address=ADDRESS, zone="dhaka"
    )
    payment = f.PaymentFactory.create(order=order, amount_paisa=order.total_paisa)
    payload = {
        "event_id": "evt-race",
        "txn_id": payment.provider_txn_id,
        "amount_paisa": payment.amount_paisa,
        "status": "succeeded",
    }

    cancelled, webhook = _race(
        lambda: payment_services.cancel_order(
            order_id=order.pk, actor="customer", reason="r", by="customer"
        ),
        lambda: payment_services.handle_webhook(
            provider="fake", payload=payload, signature=fake.sign(payload)
        ),
    )

    order.refresh_from_db()
    payment.refresh_from_db()
    if order.status == Order.Status.PAID:
        assert isinstance(cancelled, services.InvalidTransition), cancelled
        assert webhook is payment_services.WebhookOutcome.PROCESSED
        assert (payment.status, _stock(variant)) == ("succeeded", 0)
    else:
        assert order.status == Order.Status.CANCELLED
        assert cancelled == 0, cancelled
        assert webhook is payment_services.WebhookOutcome.NEEDS_REVIEW, webhook
        assert order.needs_review
        assert payment.status == "refunded"  # the refund task ran on commit (eager Celery)
        assert _stock(variant) == 1


def test_parallel_releases_give_stock_back_once() -> None:
    variant = f.VariantFactory.create(stock=5)
    order = f.OrderFactory.create()
    inventory_services.reserve(
        order_id=order.pk, lines=[(variant.pk, 3)], expires_at=timezone.now()
    )

    results = _race(*(lambda: inventory_services.release(order_id=order.pk) for _ in range(4)))

    assert sorted(results) == [0, 0, 0, 3], results  # type: ignore[type-var]
    assert _stock(variant) == 5
