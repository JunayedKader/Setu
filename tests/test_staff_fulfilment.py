"""ADM-2: the fulfilment view (filters, transitions, notes, review flag, packing slip) and the
ADM-4 action log for each staff action."""

from datetime import timedelta
from typing import Any

import pytest
from django.core import mail
from django.test import Client
from django.utils import timezone
from pytest_django import DjangoCaptureOnCommitCallbacks

from apps.accounts.models import User
from apps.inventory.models import StockReservation
from apps.orders import services as orders_services
from apps.orders.models import Order, OrderNote, OrderStatusEvent
from apps.payments.models import Payment
from apps.staff import services as staff_services
from apps.staff.models import StaffAction
from tests import factories as f
from tests.test_order_lifecycle import _pay, _place

pytestmark = pytest.mark.django_db

S = Order.Status
HTMX = {"HX-Request": "true"}


@pytest.fixture
def clerk() -> User:
    return f.UserFactory.create(role=User.Role.STAFF, email="clerk@example.com")


@pytest.fixture
def staff(client: Client, clerk: User) -> Client:
    client.force_login(clerk)
    return client


def _act(client: Client, order: Order, key: str, **data: str) -> Any:
    return client.post(f"/staff/orders/{order.number}/{key}/", data, follow=True)


def _keys(client: Client, order: Order) -> list[str]:
    response = client.get(f"/staff/orders/{order.number}/")
    return [a["transition"].key for a in response.context["actions"]]


def _status(order: Order) -> str:
    order.refresh_from_db()
    return order.status


class TestOrderList:
    def test_newest_first_with_status_badges(self, staff: Client) -> None:
        older = f.OrderFactory.create(status=S.PAID)
        newer = f.OrderFactory.create(status=S.SHIPPED)

        body = staff.get("/staff/orders/").content.decode()

        assert body.index(newer.number) < body.index(older.number)
        assert 'data-status="shipped">Shipped</span>' in body

    def test_filter_by_status(self, staff: Client) -> None:
        paid = f.OrderFactory.create(status=S.PAID)
        shipped = f.OrderFactory.create(status=S.SHIPPED)

        body = staff.get("/staff/orders/?status=paid").content.decode()

        assert paid.number in body
        assert shipped.number not in body

    def test_filter_by_payment_method_and_review_flag(self, staff: Client) -> None:
        cod = f.OrderFactory.create(payment_method="cod", status=S.CONFIRMED)
        flagged = f.OrderFactory.create(needs_review=True, review_reason="amount mismatch")

        cod_only = staff.get("/staff/orders/?payment_method=cod").content.decode()
        review_only = staff.get("/staff/orders/?needs_review=on").content.decode()

        assert cod.number in cod_only and flagged.number not in cod_only
        assert flagged.number in review_only and cod.number not in review_only

    @pytest.mark.parametrize("query", ["000123", "rina@", "01999"])
    def test_search_by_number_email_or_phone(self, staff: Client, query: str) -> None:
        match = f.OrderFactory.create(
            number="SETU-2026-000123", contact_email="rina@example.com", contact_phone="01999000000"
        )
        other = f.OrderFactory.create()

        body = staff.get("/staff/orders/", {"q": query}).content.decode()

        assert match.number in body
        assert other.number not in body

    def test_review_banner_counts_flagged_orders(self, staff: Client) -> None:
        f.OrderFactory.create(needs_review=True)
        f.OrderFactory.create(needs_review=True)

        body = staff.get("/staff/orders/").content.decode()

        assert "2 orders need review." in body

    def test_htmx_gets_only_the_results(self, staff: Client) -> None:
        order = f.OrderFactory.create()

        response = staff.get("/staff/orders/?status=pending_payment", headers=HTMX)

        body = response.content.decode()
        assert "<html" not in body
        assert order.number in body
        assert "HX-Request" in response["Vary"]

    def test_empty_states(self, staff: Client) -> None:
        assert "No orders yet" in staff.get("/staff/orders/").content.decode()
        f.OrderFactory.create()
        assert "No orders match" in staff.get("/staff/orders/?status=shipped").content.decode()

    def test_paginates_50_per_page(self, staff: Client) -> None:
        orders = [f.OrderFactory.create() for _ in range(51)]

        assert orders[0].number not in staff.get("/staff/orders/").content.decode()
        assert orders[0].number in staff.get("/staff/orders/?page=2").content.decode()

    def test_unknown_order_is_404(self, staff: Client) -> None:
        assert staff.get("/staff/orders/SETU-2026-999999/").status_code == 404


class TestWhichActions:
    @pytest.mark.parametrize(
        ("status", "payment_method", "keys"),
        [
            (S.PENDING_PAYMENT, "online", ["cancel"]),
            (S.PAID, "online", ["pack", "cancel"]),
            (S.PENDING_CONFIRMATION, "cod", ["confirm", "cancel"]),
            (S.CONFIRMED, "cod", ["pack", "cancel"]),
            (S.PACKED, "online", ["ship", "cancel"]),
            (S.SHIPPED, "online", ["deliver"]),
            (S.EXPIRED, "online", []),
            (S.CANCELLED, "online", []),
            (S.REFUNDED, "online", []),
        ],
    )
    def test_only_the_moves_ord5_allows(
        self, staff: Client, status: str, payment_method: str, keys: list[str]
    ) -> None:
        order = f.OrderFactory.create(status=status, payment_method=payment_method)

        assert _keys(staff, order) == keys

    def test_refund_is_offered_only_within_the_return_window(self, staff: Client) -> None:
        order = f.OrderFactory.create(status=S.DELIVERED)
        event = f.OrderStatusEventFactory.create(order=order, to_status=S.DELIVERED)

        assert _keys(staff, order) == ["refund"]
        assert (
            "Returns can be refunded until"
            in staff.get(f"/staff/orders/{order.number}/").content.decode()
        )

        OrderStatusEvent.objects.filter(pk=event.pk).update(
            created_at=timezone.now() - timedelta(days=8)
        )
        assert _keys(staff, order) == []

    def test_final_states_say_there_is_nothing_to_do(self, staff: Client) -> None:
        order = f.OrderFactory.create(status=S.CANCELLED)

        assert (
            "Nothing to do: this order is cancelled."
            in staff.get(f"/staff/orders/{order.number}/").content.decode()
        )


class TestTransitions:
    def test_staff_take_an_online_order_from_paid_to_delivered(
        self,
        staff: Client,
        django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
    ) -> None:
        """PLAN Phase 9 "done when": staff can take an order from paid to delivered."""
        order = _place()
        _pay(order)
        mail.outbox.clear()

        with django_capture_on_commit_callbacks(execute=True):
            for key, status in [("pack", S.PACKED), ("ship", S.SHIPPED), ("deliver", S.DELIVERED)]:
                response = _act(staff, order, key)
                assert response.status_code == 200
                assert _status(order) == status, key

        assert [e.actor for e in order.status_events.order_by("pk")][-3:] == [
            "clerk@example.com"
        ] * 3
        assert [m.subject for m in mail.outbox] == [f"Order {order.number} is on its way"]
        logged = StaffAction.objects.filter(object_repr=order.number).order_by("pk")
        assert [(a.action, a.detail["to"], a.actor_email) for a in logged] == [
            ("order.pack", "packed", "clerk@example.com"),
            ("order.ship", "shipped", "clerk@example.com"),
            ("order.deliver", "delivered", "clerk@example.com"),
        ]

    def test_cod_order_from_confirmation_to_delivery_records_the_cash(self, staff: Client) -> None:
        order = _place(method="cod")

        for key in ("confirm", "pack", "ship", "deliver"):
            _act(staff, order, key)

        assert _status(order) == S.DELIVERED
        assert StockReservation.objects.get(order=order).status == "committed"
        assert Payment.objects.get(order=order).status == "succeeded"  # cash collected

    def test_then_refund_a_return(
        self,
        staff: Client,
        django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
    ) -> None:
        order = _place()
        _pay(order)
        with django_capture_on_commit_callbacks(execute=True):
            for key in ("pack", "ship", "deliver"):
                _act(staff, order, key)
            response = _act(staff, order, "refund", **{"refund-reason": "wrong size"})

        assert _status(order) == S.REFUNDED
        assert Payment.objects.get(order=order).status == "refunded"
        assert order.status_events.last().reason == "wrong size"  # type: ignore[union-attr]
        assert "Returned goods aren&#x27;t restocked" in response.content.decode()

    def test_a_success_message_after_each_step(self, staff: Client) -> None:
        order = f.OrderFactory.create(status=S.PAID)

        response = _act(staff, order, "pack")

        assert "Marked packed." in response.content.decode()

    def test_stale_action_is_refused_and_changes_nothing(self, staff: Client) -> None:
        order = f.OrderFactory.create(status=S.PAID)  # another tab still shows "Mark shipped"

        response = _act(staff, order, "ship")

        assert _status(order) == S.PAID
        assert "isn&#x27;t possible any more" in response.content.decode()
        assert not StaffAction.objects.exists()

    def test_confirm_twice_says_nothing_to_do(self, staff: Client) -> None:
        order = _place(method="cod")
        _act(staff, order, "confirm")

        response = _act(staff, order, "confirm")

        assert "Nothing to do: someone already did that." in response.content.decode()
        assert StaffAction.objects.filter(action="order.confirm").count() == 1

    def test_refund_after_the_window_is_refused(self, staff: Client) -> None:
        order = f.OrderFactory.create(status=S.DELIVERED)
        f.OrderStatusEventFactory.create(order=order, to_status=S.DELIVERED)
        OrderStatusEvent.objects.filter(order=order).update(
            created_at=timezone.now() - timedelta(days=8)
        )

        response = _act(staff, order, "refund", **{"refund-reason": "late"})

        assert _status(order) == S.DELIVERED
        assert "the 7-day return window is over" in response.content.decode()

    def test_unknown_action_is_404_and_get_is_405(self, staff: Client) -> None:
        order = f.OrderFactory.create(status=S.PAID)

        assert staff.post(f"/staff/orders/{order.number}/explode/").status_code == 404
        assert staff.get(f"/staff/orders/{order.number}/pack/").status_code == 405


class TestCancel:
    def test_needs_a_reason(self, staff: Client) -> None:
        order = _place()

        response = staff.post(f"/staff/orders/{order.number}/cancel/", {"cancel-reason": "  "})

        assert response.status_code == 400
        assert _status(order) == S.PENDING_PAYMENT
        assert "This field is required." in response.content.decode()

    def test_cancel_and_refund_buttons_ask_first(self, staff: Client) -> None:
        order = f.OrderFactory.create(status=S.PACKED)

        body = staff.get(f"/staff/orders/{order.number}/").content.decode()

        assert f'data-confirm="Cancel order {order.number}? The customer is emailed."' in body

    def test_cancels_unpaid_and_cod_orders_and_frees_the_stock(self, staff: Client) -> None:
        online = _place(stock=5, qty=2)
        cod = _place(method="cod", stock=5, qty=2)

        for order in (online, cod):
            _act(staff, order, "cancel", **{"cancel-reason": "customer phoned"})
            assert _status(order) == S.CANCELLED
            assert order.items.get().variant.stock == 5

    def test_cancelling_a_paid_order_refunds_it(
        self,
        staff: Client,
        django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
    ) -> None:
        order = _place()
        _pay(order)

        with django_capture_on_commit_callbacks(execute=True):
            response = _act(staff, order, "cancel", **{"cancel-reason": "out of stock in store"})

        assert _status(order) == S.CANCELLED
        assert Payment.objects.get(order=order).status == "refunded"
        assert "a paid order is being refunded" in response.content.decode()
        entry = StaffAction.objects.get(action="order.cancel")
        assert entry.detail == {"to": "cancelled", "reason": "out of stock in store"}

    def test_shipped_orders_cant_be_cancelled(self, staff: Client) -> None:
        order = f.OrderFactory.create(status=S.SHIPPED)

        _act(staff, order, "cancel", **{"cancel-reason": "too late"})

        assert _status(order) == S.SHIPPED


class TestActionLog:
    def test_log_and_change_commit_together(
        self, staff: Client, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """If writing the log fails, the transition is rolled back too."""
        order = f.OrderFactory.create(status=S.PAID)

        def broken(**kwargs: Any) -> None:
            raise RuntimeError("log down")

        monkeypatch.setattr(staff_services, "log_action", broken)
        staff.raise_request_exception = False

        assert staff.post(f"/staff/orders/{order.number}/pack/").status_code == 500
        assert _status(order) == S.PAID
        assert not order.status_events.filter(to_status=S.PACKED).exists()


class TestNotes:
    def test_add_a_note(self, staff: Client) -> None:
        order = f.OrderFactory.create()

        response = staff.post(
            f"/staff/orders/{order.number}/notes/",
            {"text": "Customer asked for a call first."},
            follow=True,
        )

        note = OrderNote.objects.get(order=order)
        assert (note.author, note.text) == ("clerk@example.com", "Customer asked for a call first.")
        body = response.content.decode()
        assert "Note added." in body
        assert "Customer asked for a call first." in body
        entry = StaffAction.objects.get(action="order.note")
        assert entry.detail == {"note_id": note.pk}

    def test_empty_note_is_refused(self, staff: Client) -> None:
        order = f.OrderFactory.create()

        response = staff.post(f"/staff/orders/{order.number}/notes/", {"text": ""})

        assert response.status_code == 400
        assert not OrderNote.objects.exists()

    def test_customers_never_see_notes(self, client: Client) -> None:
        customer = f.UserFactory.create()
        order = f.OrderFactory.create(user=customer)
        orders_services.add_note(
            order_id=order.pk, author="clerk@example.com", text="Rude on the phone"
        )
        client.force_login(customer)

        assert "Rude on the phone" not in client.get(f"/orders/{order.number}/").content.decode()


class TestReview:
    def test_flagged_order_shows_the_reason(self, staff: Client) -> None:
        order = f.OrderFactory.create(
            needs_review=True, review_reason="payment txn-1: amount mismatch"
        )

        body = staff.get(f"/staff/orders/{order.number}/").content.decode()

        assert "Needs review" in body
        assert "payment txn-1: amount mismatch" in body

    def test_resolve_clears_the_flag_and_keeps_a_note(self, staff: Client) -> None:
        order = f.OrderFactory.create(
            needs_review=True, review_reason="payment txn-1: amount mismatch"
        )

        response = staff.post(
            f"/staff/orders/{order.number}/resolve-review/",
            {"note": "Refunded ৳20 by hand in the provider panel."},
            follow=True,
        )

        order.refresh_from_db()
        assert not order.needs_review and order.review_reason == ""
        note = OrderNote.objects.get(order=order)
        assert "Flagged for: payment txn-1: amount mismatch" in note.text
        assert "Refunded ৳20 by hand" in note.text
        assert "Review resolved." in response.content.decode()
        assert StaffAction.objects.filter(action="order.resolve_review").count() == 1

    def test_needs_a_note(self, staff: Client) -> None:
        order = f.OrderFactory.create(needs_review=True)

        assert (
            staff.post(f"/staff/orders/{order.number}/resolve-review/", {"note": ""}).status_code
            == 400
        )
        order.refresh_from_db()
        assert order.needs_review

    def test_resolving_an_unflagged_order_does_nothing(self, staff: Client) -> None:
        order = f.OrderFactory.create()

        response = staff.post(
            f"/staff/orders/{order.number}/resolve-review/", {"note": "done"}, follow=True
        )

        assert "isn&#x27;t flagged any more" in response.content.decode()
        assert not OrderNote.objects.exists()
        assert not StaffAction.objects.exists()

    def test_a_later_flag_starts_a_fresh_reason(self) -> None:
        order = f.OrderFactory.create()
        orders_services.flag_for_review(order_id=order.pk, reason="first")
        orders_services.resolve_review(order_id=order.pk, actor="clerk@example.com", note="ok")

        orders_services.flag_for_review(order_id=order.pk, reason="second")

        order.refresh_from_db()
        assert order.review_reason == "second"


class TestPackingSlip:
    def test_lists_what_to_pack_and_where_without_prices(self, staff: Client) -> None:
        order = _place(qty=3)
        item = order.items.get()

        page = staff.get(f"/staff/orders/{order.number}/packing-slip/").content.decode()
        slip = page[page.index('<article class="slip"') : page.index("</article>")]

        assert order.number in slip
        assert item.product_name.replace("&", "&amp;") in slip
        assert item.sku in slip
        assert '<td class="num">3</td>' in slip
        assert "Rahim" in slip and "Road 1" in slip and "01711000000" in slip
        assert "৳" not in slip  # nothing about money in the parcel
        assert "data-cash-to-collect" not in slip

    def test_cod_slip_says_how_much_cash_to_collect(self, staff: Client) -> None:
        order = _place(method="cod", qty=1)  # ৳1,000 + ৳60 delivery

        body = staff.get(f"/staff/orders/{order.number}/packing-slip/").content.decode()

        assert "Cash to collect: ৳1,060" in body

    def test_print_button_needs_javascript(self, staff: Client) -> None:
        order = f.OrderFactory.create()

        body = staff.get(f"/staff/orders/{order.number}/packing-slip/").content.decode()

        assert "data-print hidden" in body
        assert "js/setu.js" in body
