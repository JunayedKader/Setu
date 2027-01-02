"""Order lifecycle (Phase 7): the ORD-5 state machine, ORD-6 history, ORD-8 cancel rules, the
ORD-9 return window, and the email each transition sends (NTF-1, locmem backend)."""

import itertools
import re
import uuid
from datetime import timedelta
from typing import Any

import pytest
from django.core import mail
from django.db import transaction
from django.utils import timezone
from pytest_django import DjangoCaptureOnCommitCallbacks

from apps.inventory.models import StockReservation
from apps.orders import links
from apps.orders import services as orders_services
from apps.orders.models import Order, OrderStatusEvent
from apps.payments import services as payment_services
from apps.payments.models import Payment
from apps.payments.providers import fake
from tests import factories as f

pytestmark = pytest.mark.django_db

S = Order.Status
STATUSES = list(S.values)
ADDRESS = {"name": "Rahim", "address_line": "Road 1", "area": "Mirpur", "district": "Dhaka"}

# ORD-5 as written in SPEC.md, copied here on purpose (not read from the code under test).
LEGAL = {
    (S.PENDING_PAYMENT, S.PAID),
    (S.PENDING_PAYMENT, S.EXPIRED),
    (S.PENDING_PAYMENT, S.CANCELLED),
    (S.PAID, S.PACKED),
    (S.PAID, S.CANCELLED),
    (S.PENDING_CONFIRMATION, S.CONFIRMED),
    (S.PENDING_CONFIRMATION, S.CANCELLED),
    (S.CONFIRMED, S.PACKED),
    (S.CONFIRMED, S.CANCELLED),
    (S.PACKED, S.SHIPPED),
    (S.PACKED, S.CANCELLED),
    (S.SHIPPED, S.DELIVERED),
    (S.DELIVERED, S.REFUNDED),
}
# NTF-1: the email subject each status change sends; anything not listed sends nothing.
EMAIL_SUBJECTS: dict[str, str] = {
    S.PAID: "Payment received for order {number}",
    S.SHIPPED: "Order {number} is on its way",
    S.CANCELLED: "Order {number} is cancelled",
    S.REFUNDED: "Refund for order {number}",
}


def _subjects() -> list[str]:
    return [str(m.subject) for m in mail.outbox]


def _place(
    *, method: str = "online", stock: int = 5, qty: int = 2, user_id: int | None = None
) -> Order:
    """A real order (reserved stock) with its first Payment, as checkout creates them."""
    variant = f.VariantFactory.create(
        stock=stock, price_paisa=100_000, product__name="Kurta & Scarf"
    )
    order = orders_services.place_order(
        lines=[(variant.pk, qty)],
        contact=orders_services.Contact(email="buyer@example.com", phone="01711000000"),
        shipping_address=ADDRESS,
        zone="dhaka",
        payment_method=method,
        user_id=user_id,
    )
    if method == "cod":
        payment_services.record_cod_payment(order_id=order.pk)
    else:
        payment_services.start_payment(order_id=order.pk)
    return order


def _pay(order: Order) -> None:
    payment = Payment.objects.get(order=order)
    payload = {
        "event_id": uuid.uuid4().hex,
        "txn_id": payment.provider_txn_id,
        "amount_paisa": payment.amount_paisa,
        "status": "succeeded",
    }
    payment_services.handle_webhook(provider="fake", payload=payload, signature=fake.sign(payload))


def _stock(order: Order) -> int:
    return order.items.get().variant.stock


def _status(order: Order) -> str:
    order.refresh_from_db()
    return order.status


def _payment_status(order: Order) -> str:
    return Payment.objects.get(order=order).status


# ---------------------------------------------------------------------------- ORD-5 matrix
class TestStateMachine:
    @pytest.mark.parametrize(
        ("from_status", "to_status"), list(itertools.product(STATUSES, STATUSES))
    )
    def test_every_pair(
        self,
        from_status: str,
        to_status: str,
        django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
    ) -> None:
        """Legal moves succeed, are recorded (ORD-6) and send the right email (NTF-1); every
        other move raises and changes nothing."""
        order = f.OrderFactory.create(status=from_status)

        with django_capture_on_commit_callbacks(execute=True):
            if (from_status, to_status) in LEGAL:
                orders_services._transition(order, to_status, actor="tester", reason="why")
            else:
                with pytest.raises(orders_services.InvalidTransition):
                    orders_services._transition(order, to_status, actor="tester", reason="why")

        order.refresh_from_db()
        if (from_status, to_status) not in LEGAL:
            assert order.status == from_status
            assert not order.status_events.exists()
            assert mail.outbox == []
            return
        assert order.status == to_status
        event = order.status_events.get()
        assert (event.from_status, event.to_status, event.actor, event.reason) == (
            from_status,
            to_status,
            "tester",
            "why",
        )
        expected = EMAIL_SUBJECTS.get(to_status)
        assert _subjects() == ([expected.format(number=order.number)] if expected else [])
        if expected:
            assert mail.outbox[0].to == [order.contact_email]

    def test_the_code_table_matches_spec(self) -> None:
        coded = {
            (a, b)
            for a, b in itertools.product(STATUSES, STATUSES)
            if orders_services.can_transition(a, b)
        }
        assert coded == LEGAL

    def test_a_rolled_back_transition_sends_nothing(
        self, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
    ) -> None:
        order = f.OrderFactory.create(status=S.PACKED)

        with django_capture_on_commit_callbacks(execute=True):
            try:
                with transaction.atomic():
                    orders_services.ship_order(order_id=order.pk, actor="staff")
                    raise RuntimeError("boom")
            except RuntimeError:
                pass

        assert _status(order) == S.PACKED
        assert mail.outbox == []


# ---------------------------------------------------------------------------- services
class TestFulfilment:
    def test_online_order_walks_to_delivered(self) -> None:
        order = _place()
        _pay(order)

        orders_services.pack_order(order_id=order.pk, actor="staff@example.com")
        orders_services.ship_order(order_id=order.pk, actor="staff@example.com")
        payment_services.deliver_order(order_id=order.pk, actor="staff@example.com")

        assert _status(order) == S.DELIVERED
        assert list(order.status_events.values_list("to_status", flat=True)) == [
            "pending_payment",
            "paid",
            "packed",
            "shipped",
            "delivered",
        ]
        assert _payment_status(order) == "succeeded"  # untouched by delivery

    def test_cod_cash_is_recorded_on_delivery(self) -> None:
        order = _place(method="cod")
        orders_services.confirm_cod(order_id=order.pk, actor="staff")
        orders_services.pack_order(order_id=order.pk, actor="staff")
        orders_services.ship_order(order_id=order.pk, actor="staff")
        assert _payment_status(order) == "pending"

        payment_services.deliver_order(order_id=order.pk, actor="staff")

        assert (_status(order), _payment_status(order)) == ("delivered", "succeeded")

    @pytest.mark.parametrize("status", [S.PENDING_PAYMENT, S.PENDING_CONFIRMATION, S.SHIPPED])
    def test_pack_only_paid_or_confirmed(self, status: str) -> None:
        order = f.OrderFactory.create(status=status)

        with pytest.raises(orders_services.InvalidTransition):
            orders_services.pack_order(order_id=order.pk, actor="staff")

    def test_delivering_an_unshipped_cod_order_records_no_cash(self) -> None:
        order = _place(method="cod")
        orders_services.confirm_cod(order_id=order.pk, actor="staff")

        with pytest.raises(orders_services.InvalidTransition):
            payment_services.deliver_order(order_id=order.pk, actor="staff")

        assert _payment_status(order) == "pending"


class TestCancel:
    def test_customer_cancels_an_unpaid_online_order(self) -> None:
        order = _place(qty=2, stock=5)
        assert _stock(order) == 3

        payment_services.cancel_order(
            order_id=order.pk, actor="customer", reason="changed my mind", by="customer"
        )

        assert _status(order) == S.CANCELLED
        assert _stock(order) == 5  # released (INV)
        assert StockReservation.objects.get(order=order).status == "released"
        assert _payment_status(order) == "cancelled"  # closed at once, not by reconciliation
        event = order.status_events.last()
        assert event is not None
        assert (event.from_status, event.actor) == ("pending_payment", "customer")

    def test_customer_cancels_a_cod_order_awaiting_confirmation(self) -> None:
        order = _place(method="cod")

        payment_services.cancel_order(order_id=order.pk, actor="guest", reason="x", by="customer")

        assert (_status(order), _payment_status(order), _stock(order)) == (
            "cancelled",
            "cancelled",
            5,
        )

    @pytest.mark.parametrize("pay", [True, False])
    def test_customer_cannot_cancel_after_payment_or_confirmation(self, pay: bool) -> None:
        if pay:
            order = _place()
            _pay(order)
        else:
            order = _place(method="cod")
            orders_services.confirm_cod(order_id=order.pk, actor="staff")
        before = (_status(order), _payment_status(order), _stock(order))

        with pytest.raises(orders_services.InvalidTransition, match="only staff"):
            payment_services.cancel_order(
                order_id=order.pk, actor="customer", reason="x", by="customer"
            )

        assert (_status(order), _payment_status(order), _stock(order)) == before

    def test_staff_cancel_a_packed_online_order_restocks_and_refunds(
        self, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
    ) -> None:
        order = _place(qty=2, stock=5)
        _pay(order)
        orders_services.pack_order(order_id=order.pk, actor="staff")

        with django_capture_on_commit_callbacks(execute=True):
            refunds = payment_services.cancel_order(order_id=order.pk, actor="staff", reason="x")

        assert refunds == 1
        assert (_status(order), _payment_status(order), _stock(order)) == (
            "cancelled",
            "refunded",
            5,
        )
        [message] = mail.outbox
        assert "We're refunding ৳2,060" in str(message.body)

    def test_staff_cancel_a_confirmed_cod_order_restocks_without_refund(
        self, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
    ) -> None:
        order = _place(method="cod", qty=1, stock=3)
        orders_services.confirm_cod(order_id=order.pk, actor="staff")
        orders_services.pack_order(order_id=order.pk, actor="staff")
        assert _stock(order) == 2

        with django_capture_on_commit_callbacks(execute=True):
            refunds = payment_services.cancel_order(order_id=order.pk, actor="staff", reason="x")

        assert refunds == 0
        assert (_status(order), _payment_status(order), _stock(order)) == (
            "cancelled",
            "cancelled",
            3,
        )
        assert "Nothing has been charged." in str(mail.outbox[0].body)

    def test_payment_arriving_after_a_customer_cancel_is_refunded(
        self, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
    ) -> None:
        order = _place()
        payment_services.cancel_order(
            order_id=order.pk, actor="customer", reason="x", by="customer"
        )

        with django_capture_on_commit_callbacks(execute=True):
            _pay(order)

        order.refresh_from_db()
        assert (order.status, _payment_status(order), order.needs_review) == (
            "cancelled",
            "refunded",
            True,
        )


class TestReturns:
    def _delivered(self, method: str = "online") -> Order:
        order = _place(method=method, qty=1, stock=3)
        if method == "cod":
            orders_services.confirm_cod(order_id=order.pk, actor="staff")
        else:
            _pay(order)
        orders_services.pack_order(order_id=order.pk, actor="staff")
        orders_services.ship_order(order_id=order.pk, actor="staff")
        payment_services.deliver_order(order_id=order.pk, actor="staff")
        return order

    def _delivered_at(self, order: Order) -> Any:
        return OrderStatusEvent.objects.get(order=order, to_status=S.DELIVERED).created_at

    @pytest.mark.parametrize(
        "after", [timedelta(0), timedelta(days=7)], ids=["at once", "exactly 7 days"]
    )
    def test_refund_within_the_window(
        self,
        after: timedelta,
        django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
    ) -> None:
        order = self._delivered()

        with django_capture_on_commit_callbacks(execute=True):
            refunds = payment_services.refund_return(
                order_id=order.pk,
                actor="staff",
                reason="returned",
                now=self._delivered_at(order) + after,
            )

        assert refunds == 1
        assert (_status(order), _payment_status(order)) == ("refunded", "refunded")
        assert _stock(order) == 2  # returned goods are not restocked automatically
        assert _subjects() == [f"Refund for order {order.number}"]

    def test_refund_after_the_window_is_rejected(self) -> None:
        order = self._delivered()

        with pytest.raises(orders_services.ReturnWindowClosed):
            payment_services.refund_return(
                order_id=order.pk,
                actor="staff",
                reason="returned",
                now=self._delivered_at(order) + timedelta(days=7, seconds=1),
            )

        assert (_status(order), _payment_status(order)) == ("delivered", "succeeded")

    def test_return_window_closed_is_an_invalid_transition(self) -> None:
        assert issubclass(orders_services.ReturnWindowClosed, orders_services.InvalidTransition)

    def test_cod_refund_is_recorded_as_cash_handed_back(
        self, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
    ) -> None:
        order = self._delivered(method="cod")

        with django_capture_on_commit_callbacks(execute=True):
            refunds = payment_services.refund_return(order_id=order.pk, actor="staff", reason="r")

        assert refunds == 0  # nothing goes through a provider
        payment = Payment.objects.get(order=order)
        assert payment.status == "refunded"
        event = payment.events.get()
        assert event.provider_event_id == f"refund:cash:{payment.provider_txn_id}"
        assert event.payload["actor"] == "staff"
        assert "paid back to you in cash" in str(mail.outbox[0].body)
        assert not order.needs_review

    def test_only_delivered_orders(self) -> None:
        order = f.OrderFactory.create(status=S.SHIPPED)

        with pytest.raises(orders_services.InvalidTransition):
            payment_services.refund_return(order_id=order.pk, actor="staff", reason="r")


# ---------------------------------------------------------------------------- emails (NTF-1)
class TestEmails:
    def test_online_order_placed_email(
        self, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
    ) -> None:
        with django_capture_on_commit_callbacks(execute=True):
            order = _place(qty=2)

        [message] = mail.outbox
        assert message.to == ["buyer@example.com"]
        assert message.subject == f"Your Setu order {order.number}"
        body = str(message.body)
        assert "complete your payment within 15 minutes" in body
        assert "2 x Kurta & Scarf" in body  # plain text: not HTML-escaped
        assert "Subtotal: ৳2,000" in body
        assert "Shipping: ৳60" in body
        assert "Total: ৳2,060" in body
        # Read the link instead of making a second one: it contains the second it was made.
        [token] = re.findall(r"http://testserver/orders/link/([^/\s]+)/", body)
        assert links.number_from_token(token) == order.number

    def test_cod_order_placed_email(
        self, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
    ) -> None:
        with django_capture_on_commit_callbacks(execute=True):
            _place(method="cod", qty=1)

        body = str(mail.outbox[0].body)
        assert "You'll pay ৳1,060 in cash on delivery" in body
        assert "within 24 hours" in body

    def test_nothing_is_sent_when_placing_fails(
        self, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
    ) -> None:
        with (
            django_capture_on_commit_callbacks(execute=True),
            pytest.raises(orders_services.LinesUnavailable),
        ):
            _place(stock=1, qty=2)

        assert mail.outbox == []

    def test_full_online_walk_sends_the_ntf1_emails_in_order(
        self, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
    ) -> None:
        with django_capture_on_commit_callbacks(execute=True):
            order = _place()
        with django_capture_on_commit_callbacks(execute=True):
            _pay(order)
        for step in (orders_services.pack_order, orders_services.ship_order):
            with django_capture_on_commit_callbacks(execute=True):
                step(order_id=order.pk, actor="staff")
        with django_capture_on_commit_callbacks(execute=True):
            payment_services.deliver_order(order_id=order.pk, actor="staff")
        with django_capture_on_commit_callbacks(execute=True):
            payment_services.refund_return(order_id=order.pk, actor="staff", reason="r")

        n = order.number
        assert _subjects() == [
            f"Your Setu order {n}",
            f"Payment received for order {n}",
            f"Order {n} is on its way",
            f"Refund for order {n}",
        ]

    def test_shipped_cod_email_asks_for_the_cash(
        self, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
    ) -> None:
        order = _place(method="cod", qty=1)
        orders_services.confirm_cod(order_id=order.pk, actor="staff")
        orders_services.pack_order(order_id=order.pk, actor="staff")

        with django_capture_on_commit_callbacks(execute=True):
            orders_services.ship_order(order_id=order.pk, actor="staff")

        assert "Please have ৳1,060 ready" in str(mail.outbox[0].body)

    def test_cod_order_cancelled_by_the_24_hour_job_is_emailed(
        self, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
    ) -> None:
        order = _place(method="cod")

        with django_capture_on_commit_callbacks(execute=True):
            orders_services.expire_stale_orders(now=timezone.now() + timedelta(hours=25))

        assert _subjects() == [f"Order {order.number} is cancelled"]

    def test_expired_online_order_sends_nothing(
        self, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
    ) -> None:
        order = _place()

        with django_capture_on_commit_callbacks(execute=True):
            orders_services.expire_stale_orders(now=timezone.now() + timedelta(minutes=20))

        assert _status(order) == S.EXPIRED
        assert mail.outbox == []

    def test_replayed_payment_webhook_sends_one_email(
        self, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
    ) -> None:
        order = _place()
        payment = Payment.objects.get(order=order)
        payload = {
            "event_id": "evt-1",
            "txn_id": payment.provider_txn_id,
            "amount_paisa": payment.amount_paisa,
            "status": "succeeded",
        }

        with django_capture_on_commit_callbacks(execute=True):
            for _ in range(2):
                payment_services.handle_webhook(
                    provider="fake", payload=payload, signature=fake.sign(payload)
                )

        assert _subjects() == [f"Payment received for order {order.number}"]
