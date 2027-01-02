"""Customer order pages (ORD-7), self-cancel (ORD-8) by customers and through the signed email
link (guests), reorder, and the staff actions that replaced Phase 7's admin stopgap."""

import re

import pytest
from django.core import mail
from django.test import Client
from pytest_django import DjangoAssertNumQueries, DjangoCaptureOnCommitCallbacks

from apps.accounts.models import User
from apps.cart import services as cart_services
from apps.orders import links
from apps.orders import services as orders_services
from apps.orders.models import Order
from apps.payments.models import Payment
from tests import factories as f
from tests.test_order_lifecycle import _pay, _place

pytestmark = pytest.mark.django_db

S = Order.Status


@pytest.fixture
def customer(client: Client) -> User:
    user = f.UserFactory.create()
    client.force_login(user)
    return user


class TestOrderList:
    def test_requires_login(self, client: Client) -> None:
        response = client.get("/orders/")

        assert response.status_code == 302
        assert response["Location"].startswith("/accounts/login/")

    def test_shows_only_my_orders_newest_first(self, client: Client, customer: User) -> None:
        older = f.OrderFactory.create(user=customer)
        newer = f.OrderFactory.create(user=customer, status=S.PAID)
        someone_else = f.OrderFactory.create(user=f.UserFactory.create())
        guest = f.OrderFactory.create()

        page = client.get("/orders/").content.decode()

        assert page.index(newer.number) < page.index(older.number)
        assert someone_else.number not in page
        assert guest.number not in page
        assert "Paid" in page

    def test_paginates_20_per_page(self, client: Client, customer: User) -> None:
        orders = [f.OrderFactory.create(user=customer) for _ in range(21)]

        first = client.get("/orders/").content.decode()
        second = client.get("/orders/?page=2").content.decode()

        assert orders[0].number not in first  # the oldest is on page 2
        assert orders[0].number in second
        assert "Page 1 of 2" in first

    def test_empty(self, client: Client, customer: User) -> None:
        assert "haven't placed any orders" in client.get("/orders/").content.decode()

    def test_linked_from_the_account_page(self, client: Client, customer: User) -> None:
        assert 'href="/orders/"' in client.get("/accounts/").content.decode()


class TestOrderDetail:
    def test_owner_sees_items_totals_address_and_history(
        self, client: Client, customer: User
    ) -> None:
        order = _place(user_id=customer.pk, qty=2)
        _pay(order)

        page = client.get(f"/orders/{order.number}/").content.decode()

        assert "Kurta &amp; Scarf" in page
        assert "৳2,060" in page
        assert "Mirpur, Dhaka" in page
        history = page[page.index("Status history") :]
        assert history.index("Pending payment") < history.index("Paid")  # oldest first
        assert "system:webhook" not in page  # actors stay in the admin
        assert "Cancel this order" not in page  # paid: only staff can cancel (ORD-8)
        assert "Order these items again" in page

    def test_query_count_does_not_grow_with_lines(
        self, client: Client, customer: User, django_assert_max_num_queries: DjangoAssertNumQueries
    ) -> None:
        order = f.OrderFactory.create(user=customer)
        for _ in range(5):
            f.OrderItemFactory.create(order=order)
            f.OrderStatusEventFactory.create(order=order)

        with django_assert_max_num_queries(8):
            assert client.get(f"/orders/{order.number}/").status_code == 200

    def test_someone_elses_order_is_404(self, client: Client, customer: User) -> None:
        order = f.OrderFactory.create(user=f.UserFactory.create())

        assert client.get(f"/orders/{order.number}/").status_code == 404

    def test_a_guest_order_is_404_for_a_customer(self, client: Client, customer: User) -> None:
        assert client.get(f"/orders/{f.OrderFactory.create().number}/").status_code == 404

    def test_unknown_order_is_404(self, client: Client, customer: User) -> None:
        assert client.get("/orders/SETU-2026-999999/").status_code == 404


class TestCustomerCancel:
    def test_cancels_a_pending_order(
        self,
        client: Client,
        customer: User,
        django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
    ) -> None:
        order = _place(user_id=customer.pk)
        assert "Cancel this order" in client.get(f"/orders/{order.number}/").content.decode()

        with django_capture_on_commit_callbacks(execute=True):
            response = client.post(f"/orders/{order.number}/cancel/", follow=True)

        order.refresh_from_db()
        assert order.status == S.CANCELLED
        assert f"Order {order.number} is cancelled." in response.content.decode()
        assert order.status_events.last().actor == "customer"  # type: ignore[union-attr]
        assert Payment.objects.get(order=order).status == "cancelled"
        assert mail.outbox[-1].subject == f"Order {order.number} is cancelled"

    def test_refused_once_paid(self, client: Client, customer: User) -> None:
        order = _place(user_id=customer.pk)
        _pay(order)

        response = client.post(f"/orders/{order.number}/cancel/", follow=True)

        order.refresh_from_db()
        assert order.status == S.PAID
        assert "can no longer be cancelled" in response.content.decode()

    def test_someone_elses_order_is_404(self, client: Client, customer: User) -> None:
        order = _place(user_id=f.UserFactory.create().pk)

        assert client.post(f"/orders/{order.number}/cancel/").status_code == 404
        order.refresh_from_db()
        assert order.status == S.PENDING_PAYMENT

    def test_get_is_not_allowed(self, client: Client, customer: User) -> None:
        order = _place(user_id=customer.pk)

        assert client.get(f"/orders/{order.number}/cancel/").status_code == 405

    def test_requires_csrf(self, customer: User) -> None:
        order = _place(user_id=customer.pk)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(customer)

        assert csrf_client.post(f"/orders/{order.number}/cancel/").status_code == 403


class TestGuestLink:
    def _url(self, order: Order, suffix: str = "") -> str:
        return f"/orders/link/{links.make_token(order.number)}/{suffix}"

    def test_the_email_link_opens_the_order(
        self, client: Client, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
    ) -> None:
        with django_capture_on_commit_callbacks(execute=True):
            order = _place(method="cod")
        [path] = re.findall(r"https?://[^/\s]+(/orders/link/\S+)", str(mail.outbox[0].body))

        page = client.get(path).content.decode()

        assert order.number in page
        assert "Cancel this order" in page
        assert "Order these items again" not in page  # reorder is for account holders

    def test_guest_cancels_through_the_link(self, client: Client) -> None:
        order = _place(method="cod")

        url = self._url(order)  # made once: the link contains the second it was made

        response = client.post(f"{url}cancel/")

        assert response["Location"] == url
        order.refresh_from_db()
        assert order.status == S.CANCELLED
        assert order.status_events.last().actor == "guest"  # type: ignore[union-attr]

    def test_no_cancel_once_confirmed(self, client: Client) -> None:
        order = _place(method="cod")
        orders_services.confirm_cod(order_id=order.pk, actor="staff")

        assert "Cancel this order" not in client.get(self._url(order)).content.decode()
        response = client.post(self._url(order, "cancel/"), follow=True)

        assert "can no longer be cancelled" in response.content.decode()
        order.refresh_from_db()
        assert order.status == S.CONFIRMED

    @pytest.mark.parametrize("token", ["SETU-2026-000001", "bad:token", "x" * 40])
    def test_forged_or_made_up_tokens_are_404(self, client: Client, token: str) -> None:
        f.OrderFactory.create(number="SETU-2026-000001")

        assert client.get(f"/orders/link/{token}/").status_code == 404
        assert client.post(f"/orders/link/{token}/cancel/").status_code == 404

    def test_token_round_trip(self) -> None:
        token = links.make_token("SETU-2026-000123")

        assert links.number_from_token(token) == "SETU-2026-000123"
        assert links.number_from_token(token + "x") is None


class TestReorder:
    def test_copies_lines_at_current_prices(self, client: Client, customer: User) -> None:
        order = _place(user_id=customer.pk, qty=2, stock=10)
        variant = order.items.get().variant
        variant.price_paisa = 120_000
        variant.save()

        response = client.post(f"/orders/{order.number}/reorder/", follow=True)

        cart = cart_services.CartService.for_request(response.wsgi_request).view()
        [line] = cart.lines
        assert (line.variant_id, line.quantity, line.unit_price_paisa) == (variant.pk, 2, 120_000)
        assert cart.warnings == []
        added = f"Added the items from order {order.number} to your cart."
        assert added in response.content.decode()

    def test_caps_to_stock_and_skips_unavailable_lines(
        self, client: Client, customer: User
    ) -> None:
        order = f.OrderFactory.create(user=customer)
        low = f.OrderItemFactory.create(order=order, quantity=4, variant__stock=2)
        gone = f.OrderItemFactory.create(order=order, variant__product__is_active=False)
        empty = f.OrderItemFactory.create(order=order, variant__stock=0)

        response = client.post(f"/orders/{order.number}/reorder/", follow=True)

        page = response.content.decode()
        cart = cart_services.CartService.for_request(response.wsgi_request).view()
        assert [(line.variant_id, line.quantity) for line in cart.lines] == [(low.variant_id, 2)]
        assert f"Only 2 of {low.product_name} (Size: M) are available" in page
        assert f"{gone.variant.product.name} (Size: M) is no longer available" in page
        assert f"{empty.variant.product.name} (Size: M) is out of stock" in page

    def test_adds_to_what_is_already_in_the_cart_up_to_the_limit(
        self, client: Client, customer: User
    ) -> None:
        order = f.OrderFactory.create(user=customer)
        item = f.OrderItemFactory.create(order=order, quantity=6, variant__stock=50)
        cart_services.CartService(cart_services.DbCartStore(customer.pk)).add(
            variant_id=item.variant_id, quantity=7
        )

        client.post(f"/orders/{order.number}/reorder/")

        cart = cart_services.CartService(cart_services.DbCartStore(customer.pk)).view()
        assert [line.quantity for line in cart.lines] == [10]  # CRT-3 per-line limit

    def test_someone_elses_order_is_404(self, client: Client, customer: User) -> None:
        order = f.OrderFactory.create(user=f.UserFactory.create())
        f.OrderItemFactory.create(order=order)

        assert client.post(f"/orders/{order.number}/reorder/").status_code == 404

    def test_get_is_not_allowed(self, client: Client, customer: User) -> None:
        order = f.OrderFactory.create(user=customer)

        assert client.get(f"/orders/{order.number}/reorder/").status_code == 405


class TestStaffActions:
    """Phase 7's stopgap admin actions moved to the fulfilment view in Phase 9 (/staff/orders/);
    the full set of fulfilment tests is in test_staff_fulfilment.py."""

    def _act(self, admin_client: Client, order: Order, key: str, **data: str) -> str:
        response = admin_client.post(f"/staff/orders/{order.number}/{key}/", data, follow=True)
        return response.content.decode()

    def test_staff_walk_an_order_from_paid_to_refunded(
        self,
        admin_client: Client,
        django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
    ) -> None:
        order = _place()
        _pay(order)

        with django_capture_on_commit_callbacks(execute=True):
            for key, status in [
                ("pack", S.PACKED),
                ("ship", S.SHIPPED),
                ("deliver", S.DELIVERED),
                ("refund", S.REFUNDED),
            ]:
                self._act(admin_client, order, key, **{"refund-reason": "returned"})
                order.refresh_from_db()
                assert order.status == status, key

        assert Payment.objects.get(order=order).status == "refunded"
        assert order.status_events.last().actor == "admin@example.com"  # type: ignore[union-attr]
        assert [m.subject for m in mail.outbox] == [
            f"Order {order.number} is on its way",
            f"Refund for order {order.number}",
        ]

    def test_refused_orders_are_reported_and_left_alone(self, admin_client: Client) -> None:
        paid = f.OrderFactory.create(status=S.PAID)

        page = self._act(admin_client, paid, "ship")

        assert "“Mark shipped” isn&#x27;t possible any more" in page
        paid.refresh_from_db()
        assert paid.status == S.PAID

    def test_cancel_works_on_unpaid_and_cod_orders(self, admin_client: Client) -> None:
        online = _place()
        cod = _place(method="cod")

        for order in (online, cod):
            page = self._act(admin_client, order, "cancel", **{"cancel-reason": "duplicate order"})
            assert "Cancelled. Stock is back on sale" in page
            order.refresh_from_db()
            assert order.status == S.CANCELLED
