"""Checkout and accounts: ACC-2 (unverified customers can't order), guest contact details,
and the customer's address book at the address step."""

import pytest
from django.test import Client

from apps.orders import services as order_services
from apps.orders.models import Order
from tests import factories as f
from tests.checkout_helpers import ADDRESS, GUEST, place

pytestmark = pytest.mark.django_db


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

    @pytest.mark.parametrize("step", ["address", "shipping", "payment", "review"])
    def test_no_step_accepts_them(self, client: Client, step: str) -> None:
        _cart(client)
        client.force_login(f.UserFactory.create(email_verified=False))
        response = client.post(f"/checkout/{step}/", {"saved": "new", **ADDRESS}, follow=True)
        assert response.redirect_chain == [("/accounts/", 302)]
        assert "verify your email" in response.content.decode()
        assert not Order.objects.exists()
        assert client.get("/cart/").context["cart"].lines  # cart kept for after verification

    def test_verified_customer_can_order(self, client: Client) -> None:
        user = f.UserFactory.create(email_verified=True)
        _cart(client)
        client.force_login(user)
        response = place(client, address={"saved": "new", **ADDRESS})
        assert response.status_code == 302
        assert Order.objects.get().user == user


class TestGuestContactDetails:
    def test_guest_order_stores_email_and_phone(self, client: Client) -> None:
        _cart(client)
        place(client, address={**GUEST, "phone": "01811222333"})
        order = Order.objects.get()
        assert order.user is None
        assert order.contact_email == "guest@example.com"
        assert order.contact_phone == "01811222333"
        assert order.shipping_address == {**ADDRESS, "phone": "01811222333"}

    def test_guest_needs_email_and_bd_phone(self, client: Client) -> None:
        _cart(client)
        response = client.post("/checkout/address/", {**GUEST, "email": "", "phone": "12345"})
        assert response.status_code == 200
        assert set(response.context["form"].errors) == {"email", "phone"}
        # The step isn't done, so the next one sends the guest back.
        assert client.get("/checkout/shipping/")["Location"] == "/checkout/address/"


class TestAddressBook:
    def test_default_address_is_preselected(self, client: Client) -> None:
        user = f.UserFactory.create(email="rahim@example.com")
        default = f.AddressFactory.create(user=user, is_default=True, area="Gulshan")
        f.AddressFactory.create(user=user, is_default=False, area="Mirpur")
        _cart(client)
        client.force_login(user)
        form = client.get("/checkout/address/").context["form"]
        assert form.initial["saved"] == str(default.pk)
        assert [c[0] for c in form.fields["saved"].choices][-1] == "new"

    def test_saved_address_is_snapshotted_with_its_phone_and_the_account_email(
        self, client: Client
    ) -> None:
        user = f.UserFactory.create(email="rahim@example.com")
        f.AddressFactory.create(user=user, is_default=True)
        other = f.AddressFactory.create(
            user=user, is_default=False, area="Mirpur", phone="01999888777"
        )
        _cart(client)
        client.force_login(user)

        place(client, address={"saved": str(other.pk)})

        order = Order.objects.get()
        assert order.contact_email == "rahim@example.com"
        assert order.contact_phone == "01999888777"
        assert order.shipping_address["area"] == "Mirpur"
        # Editing the address book afterwards doesn't change the order.
        other.area = "Uttara"
        other.save()
        order.refresh_from_db()
        assert order.shipping_address["area"] == "Mirpur"

    def test_someone_elses_address_is_refused(self, client: Client) -> None:
        stranger = f.AddressFactory.create()
        user = f.UserFactory.create()
        _cart(client)
        client.force_login(user)
        response = client.post("/checkout/address/", {"saved": str(stranger.pk)})
        assert response.status_code == 200
        assert "saved" in response.context["form"].errors

    def test_new_address_needs_every_field_and_is_not_saved(self, client: Client) -> None:
        user = f.UserFactory.create()
        _cart(client)
        client.force_login(user)
        response = client.post("/checkout/address/", {"saved": "new", "name": "Rahim"})
        assert response.status_code == 200
        assert "address_line" in response.context["form"].errors

        place(client, address={"saved": "new", **ADDRESS})
        assert Order.objects.get().shipping_address == ADDRESS
        assert not user.addresses.exists()

    def test_no_saved_address_offers_only_a_new_one(self, client: Client) -> None:
        user = f.UserFactory.create()
        _cart(client)
        client.force_login(user)
        form = client.get("/checkout/address/").context["form"]
        assert form.fields["saved"].choices == [("new", "A new address")]
