"""The multi-step checkout (ORD-1), shipping choice (SHP-1/2), COD (PAY-10, INV-5) and the
read-only Order admin, with COD confirmation in the staff fulfilment view."""

import pytest
from django.test import Client

from apps.catalog.models import Variant
from apps.inventory.models import StockReservation
from apps.orders.models import Order
from apps.payments.models import Payment
from tests import factories as f
from tests.checkout_helpers import GUEST, fill_steps, place

pytestmark = pytest.mark.django_db


def _cart(client: Client, *, price_paisa: int = 100_000, quantity: int = 1) -> Variant:
    variant = f.VariantFactory.create(stock=10, price_paisa=price_paisa, product__name="Kettle")
    client.post("/cart/add/", {"variant_id": variant.pk, "quantity": quantity})
    return variant


class TestSteps:
    def test_entry_point_starts_at_the_address(self, client: Client) -> None:
        _cart(client)
        assert client.get("/checkout/")["Location"] == "/checkout/address/"

    @pytest.mark.parametrize(
        ("done", "url", "expected"),
        [
            ([], "/checkout/shipping/", "/checkout/address/"),
            ([], "/checkout/review/", "/checkout/address/"),
            (["address"], "/checkout/payment/", "/checkout/shipping/"),
            (["address", "shipping"], "/checkout/review/", "/checkout/payment/"),
        ],
    )
    def test_skipping_a_step_sends_you_back_to_it(
        self, client: Client, done: list[str], url: str, expected: str
    ) -> None:
        _cart(client)
        if "address" in done:
            client.post("/checkout/address/", GUEST)
        if "shipping" in done:
            client.post("/checkout/shipping/", {"zone": "dhaka"})
        assert client.get(url)["Location"] == expected

    def test_entry_point_resumes_at_review_once_everything_is_answered(
        self, client: Client
    ) -> None:
        _cart(client)
        fill_steps(client)
        assert client.get("/checkout/")["Location"] == "/checkout/review/"

    def test_every_step_renders_with_a_progress_list(self, client: Client) -> None:
        _cart(client)
        fill_steps(client)
        for step in ("address", "shipping", "payment", "review"):
            page = client.get(f"/checkout/{step}/")
            assert page.status_code == 200
            assert 'aria-label="Checkout steps"' in page.content.decode()

    def test_empty_cart_goes_back_to_the_cart(self, client: Client) -> None:
        assert client.get("/checkout/address/")["Location"] == "/cart/"

    def test_answers_are_kept_when_going_back(self, client: Client) -> None:
        _cart(client)
        fill_steps(client, zone="outside", payment_method="cod")
        assert client.get("/checkout/address/").context["form"].initial["area"] == "Dhanmondi"
        assert client.get("/checkout/shipping/").context["selected"] == "outside"
        assert client.get("/checkout/payment/").context["selected"] == "cod"

    def test_unknown_zone_is_refused(self, client: Client) -> None:
        _cart(client)
        client.post("/checkout/address/", GUEST)
        response = client.post("/checkout/shipping/", {"zone": "mars"})
        assert response.status_code == 200
        assert "zone" in response.context["form"].errors


class TestShipping:
    def test_options_show_the_zone_prices(self, client: Client) -> None:
        _cart(client)
        client.post("/checkout/address/", GUEST)
        page = client.get("/checkout/shipping/").content.decode()
        assert 'radio-card__title">Inside Dhaka</span>' in page
        assert 'radio-card__aside">৳60</span>' in page
        assert 'radio-card__title">Outside Dhaka</span>' in page
        assert 'radio-card__aside">৳120</span>' in page

    def test_free_from_3000(self, client: Client) -> None:
        _cart(client, price_paisa=300_000)
        client.post("/checkout/address/", GUEST)
        assert [o[2] for o in client.get("/checkout/shipping/").context["options"]] == [0, 0]

    def test_chosen_zone_is_charged(self, client: Client) -> None:
        _cart(client)
        place(client, zone="outside")
        order = Order.objects.get()
        assert (order.shipping_paisa, order.total_paisa) == (12_000, 112_000)


class TestPaymentStep:
    def test_cod_offered_up_to_10000(self, client: Client) -> None:
        _cart(client, price_paisa=1_000_000)  # ৳10,000, free shipping
        client.post("/checkout/address/", GUEST)
        client.post("/checkout/shipping/", {"zone": "dhaka"})
        options = client.get("/checkout/payment/").context["options"]
        assert [value for value, _ in options] == ["online", "cod"]

    def test_only_online_above_10000(self, client: Client) -> None:
        _cart(client, price_paisa=1_000_100)
        client.post("/checkout/address/", GUEST)
        client.post("/checkout/shipping/", {"zone": "dhaka"})
        page = client.get("/checkout/payment/")
        assert [value for value, _ in page.context["options"]] == ["online"]
        assert "Cash on delivery is available for orders up to ৳10,000." in page.content.decode()
        response = client.post("/checkout/payment/", {"payment_method": "cod"})
        assert response.status_code == 200
        assert "payment_method" in response.context["form"].errors


class TestReview:
    def test_shows_lines_address_and_totals(self, client: Client) -> None:
        _cart(client, quantity=2)
        fill_steps(client, zone="outside", payment_method="cod")
        page = client.get("/checkout/review/").content.decode()
        for text in (
            "Kettle",
            "৳2,000",
            "Outside Dhaka",
            "৳120",
            "৳2,120",
            "Dhanmondi",
            "Cash on delivery",
            "guest@example.com",
        ):
            assert text in page

    def test_a_cart_change_after_review_sends_you_to_the_cart(self, client: Client) -> None:
        variant = _cart(client)
        fill_steps(client)
        Variant.objects.filter(pk=variant.pk).update(price_paisa=150_000)

        response = client.post("/checkout/review/", follow=True)

        assert response.redirect_chain == [("/cart/", 302)]
        assert "The price of Kettle (Size: M) changed" in response.content.decode()
        assert not Order.objects.exists()

    def test_cod_that_went_over_the_limit_goes_back_to_payment(self, client: Client) -> None:
        variant = _cart(client, price_paisa=1_000_000)
        fill_steps(client, payment_method="cod")
        client.post(f"/cart/{variant.pk}/update/", {"quantity": 2})  # now ৳20,000

        response = client.post("/checkout/review/", follow=True)

        assert response.redirect_chain == [("/checkout/payment/", 302)]
        assert "only available for orders up to ৳10,000" in response.content.decode()
        assert not Order.objects.exists()


class TestPlaceOrder:
    def test_online_order_goes_to_the_provider(self, client: Client) -> None:
        _cart(client)
        response = place(client)
        payment = Payment.objects.get()
        assert response["Location"] == f"/payments/fake/pay/{payment.provider_txn_id}/"
        assert Order.objects.get().status == "pending_payment"

    def test_cod_order_is_placed_with_a_pending_cod_payment(self, client: Client) -> None:
        variant = _cart(client, quantity=2)

        response = place(client, payment_method="cod")

        order = Order.objects.get()
        assert response["Location"] == f"/checkout/placed/{order.number}/"
        assert (order.payment_method, order.status, order.total_paisa) == (
            "cod",
            "pending_confirmation",
            206_000,
        )
        # PAY-2: no provider page; the cash is recorded on delivery (Phase 7).
        payment = Payment.objects.get()
        assert (payment.order_id, payment.provider, payment.status) == (order.pk, "cod", "pending")
        assert payment.amount_paisa == order.total_paisa
        assert StockReservation.objects.get(order=order).status == "active"
        variant.refresh_from_db()
        assert variant.stock == 8
        page = client.get(response["Location"]).content.decode()
        assert order.number in page
        assert "within 24 hours" in page
        assert "৳2,060" in page

    def test_placing_clears_the_cart_and_the_checkout(self, client: Client) -> None:
        _cart(client)
        place(client, payment_method="cod")
        assert not client.get("/cart/").context["cart"].lines
        assert "checkout" not in client.session

    def test_placed_page_is_only_for_the_session_that_placed_it(self, client: Client) -> None:
        _cart(client)
        place(client, payment_method="cod")
        number = Order.objects.get().number
        assert Client().get(f"/checkout/placed/{number}/").status_code == 404
        assert client.get("/checkout/placed/SETU-2026-999999/").status_code == 404


@pytest.fixture
def staff_client(client: Client) -> Client:
    admin = f.UserFactory.create(email="boss@example.com", role="admin", is_superuser=True)
    client.force_login(admin)
    return client


class TestOrderAdmin:
    def test_lists_orders_read_only(self, staff_client: Client) -> None:
        order = f.OrderFactory.create()
        assert order.number in staff_client.get("/admin/orders/order/").content.decode()
        assert staff_client.get(f"/admin/orders/order/{order.pk}/change/").status_code == 200
        assert staff_client.get("/admin/orders/order/add/").status_code == 403

    def test_staff_confirm_cod_orders_in_the_fulfilment_view(self, staff_client: Client) -> None:
        # Phase 9: the admin's "confirm" action moved to /staff/orders/<number>/confirm/.
        variant = f.VariantFactory.create(stock=3)
        cod = f.OrderFactory.create(
            status=Order.Status.PENDING_CONFIRMATION, payment_method=Order.PaymentMethod.COD
        )
        StockReservation.objects.create(
            order=cod, variant=variant, quantity=1, expires_at=cod.created_at
        )
        online = f.OrderFactory.create()

        confirmed = staff_client.post(f"/staff/orders/{cod.number}/confirm/", follow=True)
        refused = staff_client.post(f"/staff/orders/{online.number}/confirm/", follow=True)

        assert "Order confirmed." in confirmed.content.decode()
        assert "isn&#x27;t possible any more" in refused.content.decode()
        cod.refresh_from_db()
        online.refresh_from_db()
        assert (cod.status, online.status) == ("confirmed", "pending_payment")
        assert StockReservation.objects.get(order=cod).status == "committed"
        event = cod.status_events.get()
        assert event.actor == "boss@example.com"
