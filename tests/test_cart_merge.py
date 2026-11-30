"""CRT-2: on login the guest (session) cart merges into the customer's database cart.

Quantities are added together, then capped at available stock and the per-line limit (10).
The customer is told about anything that was capped or dropped.
"""

import pytest
from django.test import Client

from apps.accounts.models import User
from apps.cart.models import Cart, CartItem
from apps.catalog.models import Variant
from tests import factories as f
from tests.accounts_helpers import STRONG_PASSWORD

pytestmark = pytest.mark.django_db

EMAIL = "a@example.com"


def _guest_add(client: Client, variant: Variant, quantity: int) -> None:
    # follow=True renders the cart page, which uses up the "Added to cart." message, so only
    # the merge's own messages are left for the page after login.
    response = client.post(
        "/cart/add/", {"variant_id": variant.pk, "quantity": quantity}, follow=True
    )
    assert response.redirect_chain == [("/cart/", 302)]


def _login(client: Client) -> list[str]:
    """Log in through the real form; return the messages shown on the page after the redirect."""
    response = client.post(
        "/accounts/login/", {"email": EMAIL, "password": STRONG_PASSWORD}, follow=True
    )
    assert response.status_code == 200
    assert response.wsgi_request.user.is_authenticated
    return [str(m) for m in response.context["messages"]]


def _saved(email: str = EMAIL) -> dict[int, int]:
    """The customer's database cart as {variant_id: quantity}."""
    rows = CartItem.objects.filter(cart__user__email=email).values_list("variant_id", "quantity")
    return dict(rows)


@pytest.fixture
def customer() -> User:
    return f.UserFactory.create(email=EMAIL, password=STRONG_PASSWORD)


class TestMerge:
    def test_guest_cart_moves_into_an_empty_customer_cart(
        self, client: Client, customer: User
    ) -> None:
        variant = f.VariantFactory.create(stock=5)
        _guest_add(client, variant, 2)

        _login(client)

        assert _saved() == {variant.pk: 2}
        assert "cart" not in client.session  # the session cart is emptied after merging

    def test_quantities_of_the_same_variant_are_added(self, client: Client, customer: User) -> None:
        variant = f.VariantFactory.create(stock=8)
        f.CartItemFactory.create(cart__user=customer, variant=variant, quantity=3)
        _guest_add(client, variant, 4)

        messages = _login(client)

        assert _saved() == {variant.pk: 7}
        assert messages == []  # nothing capped, nothing to report

    def test_lines_only_in_one_cart_are_all_kept(self, client: Client, customer: User) -> None:
        saved = f.VariantFactory.create(stock=5)
        guest = f.VariantFactory.create(stock=5)
        f.CartItemFactory.create(cart__user=customer, variant=saved, quantity=1)
        _guest_add(client, guest, 2)

        _login(client)

        assert _saved() == {saved.pk: 1, guest.pk: 2}

    def test_sum_is_capped_at_stock_and_the_customer_is_told(
        self, client: Client, customer: User
    ) -> None:
        variant = f.VariantFactory.create(stock=5, product__name="Blue Shirt")
        f.CartItemFactory.create(cart__user=customer, variant=variant, quantity=3)
        _guest_add(client, variant, 4)

        messages = _login(client)

        assert _saved() == {variant.pk: 5}
        assert messages == [
            "Only 5 of Blue Shirt (Size: M) are available, so the quantity is now 5."
        ]

    def test_sum_is_capped_at_the_per_line_limit(self, client: Client, customer: User) -> None:
        variant = f.VariantFactory.create(stock=50, product__name="Socks")
        f.CartItemFactory.create(cart__user=customer, variant=variant, quantity=7)
        _guest_add(client, variant, 6)

        messages = _login(client)

        assert _saved() == {variant.pk: 10}
        assert messages == [
            "You can have at most 10 of Socks (Size: M), so the quantity is now 10."
        ]

    def test_line_that_went_out_of_stock_is_dropped_and_reported(
        self, client: Client, customer: User
    ) -> None:
        variant = f.VariantFactory.create(stock=3, product__name="Last Lamp")
        _guest_add(client, variant, 2)
        Variant.objects.filter(pk=variant.pk).update(stock=0)

        messages = _login(client)

        assert _saved() == {}
        assert messages == ["Last Lamp (Size: M) is out of stock and was removed from your cart."]

    def test_deactivated_product_is_dropped_as_no_longer_available(
        self, client: Client, customer: User
    ) -> None:
        variant = f.VariantFactory.create(stock=3, product__name="Old Mug")
        _guest_add(client, variant, 1)
        variant.product.is_active = False
        variant.product.save()

        messages = _login(client)

        assert _saved() == {}
        assert messages == [
            "Old Mug (Size: M) is no longer available and was removed from your cart."
        ]

    def test_empty_guest_cart_leaves_the_customer_cart_alone(
        self, client: Client, customer: User
    ) -> None:
        variant = f.VariantFactory.create(stock=5)
        f.CartItemFactory.create(cart__user=customer, variant=variant, quantity=2)

        messages = _login(client)

        assert _saved() == {variant.pk: 2}
        assert messages == []

    def test_merge_does_not_touch_another_customers_cart(
        self, client: Client, customer: User
    ) -> None:
        other = f.UserFactory.create(email="b@example.com")
        variant = f.VariantFactory.create(stock=5)
        f.CartItemFactory.create(cart__user=other, variant=variant, quantity=1)
        _guest_add(client, variant, 2)

        _login(client)

        assert _saved("b@example.com") == {variant.pk: 1}
        assert _saved() == {variant.pk: 2}


def test_registering_moves_the_guest_cart_to_the_new_account(client: Client) -> None:
    variant = f.VariantFactory.create(stock=5)
    _guest_add(client, variant, 3)

    client.post(
        "/accounts/register/",
        {"email": "new@example.com", "password": STRONG_PASSWORD,
         "password_confirm": STRONG_PASSWORD},
    )  # fmt: skip

    assert _saved("new@example.com") == {variant.pk: 3}


def test_logout_empties_the_guest_cart_but_keeps_the_saved_one(
    client: Client, customer: User
) -> None:
    variant = f.VariantFactory.create(stock=5)
    _guest_add(client, variant, 2)
    _login(client)

    client.post("/accounts/logout/")

    assert client.get("/cart/").context["cart"].lines == []
    assert Cart.objects.get(user=customer).items.count() == 1
    # Logging back in shows the saved cart again, without doubling it.
    _login(client)
    assert _saved() == {variant.pk: 2}
