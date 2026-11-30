"""Checkout and accounts: ACC-2 (unverified customers can't order), guest contact details."""

import pytest
from django.test import Client

from apps.orders import services as order_services
from apps.orders.models import Order
from tests import factories as f

pytestmark = pytest.mark.django_db

CHECKOUT = {
    "email": "guest@example.com",
    "phone": "01711000000",
    "name": "Rahim Uddin",
    "address_line": "House 1, Road 2",
    "area": "Dhanmondi",
    "district": "Dhaka",
    "zone": "dhaka",
}
ADDRESS = {k: CHECKOUT[k] for k in ("name", "phone", "address_line", "area", "district")}


def _cart(client: Client) -> None:
    variant = f.VariantFactory.create(stock=5)
    client.post("/cart/add/", {"variant_id": variant.pk, "quantity": 1})


def _place(user_id: int | None) -> Order:
    variant = f.VariantFactory.create(stock=5)
    return order_services.place_order(
        lines=[(variant.pk, 1)],
        contact=order_services.Contact(email="a@example.com", phone="01711000000"),
        shipping_address=ADDRESS,
        zone="dhaka",
        user_id=user_id,
    )


class TestUnverifiedCustomerCannotOrder:
    def test_service_refuses_and_creates_nothing(self) -> None:
        user = f.UserFactory.create(email_verified=False)
        with pytest.raises(order_services.EmailNotVerified):
            _place(user.pk)
        assert not Order.objects.exists()

    def test_service_refuses_an_inactive_user(self) -> None:
        user = f.UserFactory.create(email_verified=True, is_active=False)
        with pytest.raises(order_services.EmailNotVerified):
            _place(user.pk)

    def test_checkout_page_sends_them_to_verify(self, client: Client) -> None:
        _cart(client)
        client.force_login(f.UserFactory.create(email_verified=False))
        response = client.get("/checkout/")
        assert response.status_code == 302
        assert response["Location"] == "/accounts/"

    def test_posting_the_form_creates_no_order(self, client: Client) -> None:
        _cart(client)
        client.force_login(f.UserFactory.create(email_verified=False))
        response = client.post("/checkout/", CHECKOUT, follow=True)
        assert "verify your email" in response.content.decode()
        assert not Order.objects.exists()
        assert client.get("/cart/").context["cart"].lines  # cart kept for after verification

    def test_verified_customer_can_order(self, client: Client) -> None:
        user = f.UserFactory.create(email_verified=True)
        _cart(client)
        client.force_login(user)
        response = client.post("/checkout/", CHECKOUT)
        assert response.status_code == 302
        assert Order.objects.get().user == user


class TestGuestContactDetails:
    def test_guest_order_stores_email_and_phone(self, client: Client) -> None:
        _cart(client)
        client.post("/checkout/", {**CHECKOUT, "phone": "01811222333"})
        order = Order.objects.get()
        assert order.user is None
        assert order.contact_email == "guest@example.com"
        assert order.contact_phone == "01811222333"

    def test_guest_needs_email_and_bd_phone(self, client: Client) -> None:
        _cart(client)
        response = client.post("/checkout/", {**CHECKOUT, "email": "", "phone": "12345"})
        assert response.status_code == 200
        assert not Order.objects.exists()


class TestPrefill:
    def test_checkout_is_prefilled_from_account_and_default_address(self, client: Client) -> None:
        user = f.UserFactory.create(email="rahim@example.com")
        f.AddressFactory.create(user=user, is_default=True, area="Gulshan", phone="01999888777")
        f.AddressFactory.create(user=user, is_default=False, area="Mirpur")
        _cart(client)
        client.force_login(user)
        form = client.get("/checkout/").context["form"]
        assert form.initial["email"] == "rahim@example.com"
        assert form.initial["area"] == "Gulshan"
        assert form.initial["phone"] == "01999888777"

    def test_no_address_prefills_only_the_email(self, client: Client) -> None:
        user = f.UserFactory.create(email="rahim@example.com")
        _cart(client)
        client.force_login(user)
        form = client.get("/checkout/").context["form"]
        assert form.initial == {"email": "rahim@example.com"}
