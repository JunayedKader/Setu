"""Cart: CRT-1 (one CartService for session and database carts), CRT-3 (1 to min(stock, 10)),
CRT-4 (totals and price/stock-changed warnings), CRT-5 (HTMX add/update/remove).

Most tests run twice, as a guest (session cart) and as a logged-in customer (database cart),
to show that both carts follow the same rules. The merge on login is in test_cart_merge.py.
"""

import pytest
from django.test import Client

from apps.cart import services
from apps.cart.models import Cart, CartItem
from apps.catalog.models import Variant
from tests import factories as f

pytestmark = pytest.mark.django_db

HTMX = {"HX-Request": "true"}


@pytest.fixture(params=["guest", "customer"])
def shopper(request: pytest.FixtureRequest, client: Client) -> Client:
    if request.param == "customer":
        client.force_login(f.UserFactory.create())
    return client


def _add(client: Client, variant: Variant, quantity: int = 1) -> str:
    """Add through the real endpoint, following the redirect; return the page text."""
    response = client.post(
        "/cart/add/", {"variant_id": variant.pk, "quantity": quantity}, follow=True
    )
    return response.content.decode()


def _cart(client: Client) -> services.CartView:
    cart: services.CartView = client.get("/cart/").context["cart"]
    return cart


def _quantities(client: Client) -> dict[int, int]:
    return {line.variant_id: line.quantity for line in _cart(client).lines}


class TestAdd:
    def test_adds_a_line(self, shopper: Client) -> None:
        variant = f.VariantFactory.create(stock=5)
        assert "Added to cart." in _add(shopper, variant, 2)
        assert _quantities(shopper) == {variant.pk: 2}

    def test_adding_again_adds_to_the_line(self, shopper: Client) -> None:
        variant = f.VariantFactory.create(stock=5)
        _add(shopper, variant, 2)
        _add(shopper, variant, 1)
        assert _quantities(shopper) == {variant.pk: 3}

    def test_cannot_go_over_stock(self, shopper: Client) -> None:
        variant = f.VariantFactory.create(stock=3)
        _add(shopper, variant, 2)
        page = _add(shopper, variant, 2)
        assert "You can have at most 3 of this item (you already have 2 in your cart)." in page
        assert _quantities(shopper) == {variant.pk: 2}

    def test_cannot_go_over_ten_even_with_plenty_of_stock(self, shopper: Client) -> None:
        variant = f.VariantFactory.create(stock=100)
        assert "You can add at most 10 of this item." in _add(shopper, variant, 11)
        _add(shopper, variant, 10)
        assert _quantities(shopper) == {variant.pk: 10}

    @pytest.mark.parametrize("quantity", ["0", "-1", "abc"])
    def test_refuses_bad_quantities(self, shopper: Client, quantity: str) -> None:
        variant = f.VariantFactory.create(stock=5)
        shopper.post("/cart/add/", {"variant_id": variant.pk, "quantity": quantity})
        assert _quantities(shopper) == {}

    def test_out_of_stock_variant_is_refused(self, shopper: Client) -> None:
        variant = f.VariantFactory.create(stock=0)
        assert "This product is out of stock." in _add(shopper, variant)
        assert _quantities(shopper) == {}

    def test_inactive_product_is_refused_as_unavailable(self, shopper: Client) -> None:
        variant = f.VariantFactory.create(stock=5, product__is_active=False)
        assert "This product is no longer available." in _add(shopper, variant)
        assert _quantities(shopper) == {}

    def test_unknown_variant_is_refused(self, shopper: Client) -> None:
        response = shopper.post("/cart/add/", {"variant_id": 999_999}, follow=True)
        assert "This product is no longer available." in response.content.decode()

    def test_add_is_post_only(self, shopper: Client) -> None:
        assert shopper.get("/cart/add/").status_code == 405


class TestUpdateAndRemove:
    def test_update_sets_the_quantity(self, shopper: Client) -> None:
        variant = f.VariantFactory.create(stock=5)
        _add(shopper, variant, 1)
        shopper.post(f"/cart/{variant.pk}/update/", {"quantity": 4})
        assert _quantities(shopper) == {variant.pk: 4}

    @pytest.mark.parametrize("quantity", [0, 6])
    def test_update_outside_1_to_stock_is_refused(self, shopper: Client, quantity: int) -> None:
        variant = f.VariantFactory.create(stock=5)
        _add(shopper, variant, 2)
        response = shopper.post(f"/cart/{variant.pk}/update/", {"quantity": quantity}, follow=True)
        assert "Choose a quantity from 1 to 5." in response.content.decode()
        assert _quantities(shopper) == {variant.pk: 2}

    def test_update_of_a_line_not_in_the_cart_is_refused(self, shopper: Client) -> None:
        variant = f.VariantFactory.create(stock=5)
        response = shopper.post(f"/cart/{variant.pk}/update/", {"quantity": 1}, follow=True)
        assert "This item is not in your cart." in response.content.decode()
        assert _quantities(shopper) == {}

    def test_update_with_a_non_number_is_refused(self, shopper: Client) -> None:
        variant = f.VariantFactory.create(stock=5)
        _add(shopper, variant, 2)
        response = shopper.post(f"/cart/{variant.pk}/update/", {"quantity": "x"}, follow=True)
        assert "Enter a whole number." in response.content.decode()

    def test_remove_takes_the_line_out(self, shopper: Client) -> None:
        keep = f.VariantFactory.create(stock=5)
        drop = f.VariantFactory.create(stock=5)
        _add(shopper, keep)
        _add(shopper, drop)
        shopper.post(f"/cart/{drop.pk}/remove/")
        assert _quantities(shopper) == {keep.pk: 1}

    def test_removing_a_missing_line_is_harmless(self, shopper: Client) -> None:
        response = shopper.post("/cart/12345/remove/")
        assert response.status_code == 302
        assert _quantities(shopper) == {}

    @pytest.mark.parametrize("action", ["update", "remove"])
    def test_update_and_remove_are_post_only(self, shopper: Client, action: str) -> None:
        assert shopper.get(f"/cart/1/{action}/").status_code == 405


class TestTotalsAndWarnings:
    def test_line_totals_and_subtotal(self, shopper: Client) -> None:
        a = f.VariantFactory.create(stock=5, price_paisa=125_000)
        b = f.VariantFactory.create(stock=5, price_paisa=9_950)
        _add(shopper, a, 2)
        _add(shopper, b, 3)
        cart = _cart(shopper)
        assert [line.line_total_paisa for line in cart.lines] == [250_000, 29_850]
        assert cart.subtotal_paisa == 279_850
        page = shopper.get("/cart/").content.decode()
        assert "৳2,500" in page
        assert "৳298.50" in page
        assert "৳2,798.50" in page

    def test_price_change_is_reported_once(self, shopper: Client) -> None:
        variant = f.VariantFactory.create(stock=5, price_paisa=100_000, product__name="Kettle")
        _add(shopper, variant)
        Variant.objects.filter(pk=variant.pk).update(price_paisa=120_000)

        page = shopper.get("/cart/").content.decode()
        assert "The price of Kettle (Size: M) changed from ৳1,000 to ৳1,200." in page
        assert _cart(shopper).subtotal_paisa == 120_000  # always the current price
        # Shown once: the new price is now the baseline.
        assert _cart(shopper).warnings == []

    def test_adding_more_keeps_a_pending_price_warning(self, shopper: Client) -> None:
        variant = f.VariantFactory.create(stock=5, price_paisa=100_000, product__name="Kettle")
        _add(shopper, variant)
        Variant.objects.filter(pk=variant.pk).update(price_paisa=90_000)
        page = _add(shopper, variant)  # the redirect lands on the cart page
        assert "The price of Kettle (Size: M) changed from ৳1,000 to ৳900." in page

    def test_stock_below_the_quantity_reduces_the_line(self, shopper: Client) -> None:
        variant = f.VariantFactory.create(stock=5, product__name="Vase")
        _add(shopper, variant, 4)
        Variant.objects.filter(pk=variant.pk).update(stock=2)

        page = shopper.get("/cart/").content.decode()
        assert "Only 2 of Vase (Size: M) are available, so the quantity is now 2." in page
        assert _quantities(shopper) == {variant.pk: 2}  # never more than stock

    def test_stock_changes_above_the_quantity_are_not_reported(self, shopper: Client) -> None:
        variant = f.VariantFactory.create(stock=5)
        _add(shopper, variant, 2)
        Variant.objects.filter(pk=variant.pk).update(stock=3)
        assert _cart(shopper).warnings == []

    def test_out_of_stock_line_is_removed(self, shopper: Client) -> None:
        variant = f.VariantFactory.create(stock=5, product__name="Vase")
        _add(shopper, variant, 1)
        Variant.objects.filter(pk=variant.pk).update(stock=0)

        page = shopper.get("/cart/").content.decode()
        assert "Vase (Size: M) is out of stock and was removed from your cart." in page
        assert _quantities(shopper) == {}

    def test_deactivated_product_is_removed_as_no_longer_available(self, shopper: Client) -> None:
        variant = f.VariantFactory.create(stock=5, product__name="Vase")
        _add(shopper, variant, 1)
        variant.product.is_active = False
        variant.product.save()

        page = shopper.get("/cart/").content.decode()
        assert "Vase (Size: M) is no longer available and was removed from your cart." in page
        assert "out of stock" not in page
        assert _quantities(shopper) == {}

    def test_deleted_variant_is_removed(self, shopper: Client) -> None:
        variant = f.VariantFactory.create(stock=5)
        _add(shopper, variant, 1)
        variant.delete()
        assert _quantities(shopper) == {}

    def test_product_name_is_escaped_once(self, shopper: Client) -> None:
        variant = f.VariantFactory.create(stock=5, product__name="Salt & <Pepper>")
        _add(shopper, variant, 3)
        Variant.objects.filter(pk=variant.pk).update(stock=1)
        page = shopper.get("/cart/").content.decode()
        assert "Only 1 of Salt &amp; &lt;Pepper&gt; (Size: M) are available" in page


class TestHtmx:
    def test_add_returns_a_status_fragment(self, shopper: Client) -> None:
        variant = f.VariantFactory.create(stock=5)
        response = shopper.post(
            "/cart/add/", {"variant_id": variant.pk, "quantity": 1}, headers=HTMX
        )
        assert response.status_code == 200
        body = response.content.decode()
        assert "Added to cart" in body
        assert "<html" not in body  # a fragment, not a page
        assert _quantities(shopper) == {variant.pk: 1}

    def test_add_error_is_shown_in_the_fragment(self, shopper: Client) -> None:
        variant = f.VariantFactory.create(stock=0)
        response = shopper.post("/cart/add/", {"variant_id": variant.pk}, headers=HTMX)
        assert response.status_code == 200
        assert 'role="alert">This product is out of stock.' in response.content.decode()

    def test_update_returns_the_cart_fragment_with_new_totals(self, shopper: Client) -> None:
        variant = f.VariantFactory.create(stock=5, price_paisa=10_000)
        _add(shopper, variant, 1)
        response = shopper.post(f"/cart/{variant.pk}/update/", {"quantity": 3}, headers=HTMX)
        body = response.content.decode()
        assert response.status_code == 200
        assert "<html" not in body
        assert "data-subtotal>৳300<" in body

    def test_update_error_is_shown_in_the_cart_fragment(self, shopper: Client) -> None:
        variant = f.VariantFactory.create(stock=5)
        _add(shopper, variant, 1)
        response = shopper.post(f"/cart/{variant.pk}/update/", {"quantity": 9}, headers=HTMX)
        assert 'role="alert">Choose a quantity from 1 to 5.' in response.content.decode()

    def test_remove_returns_the_cart_fragment(self, shopper: Client) -> None:
        variant = f.VariantFactory.create(stock=5)
        _add(shopper, variant, 1)
        response = shopper.post(f"/cart/{variant.pk}/remove/", headers=HTMX)
        assert "Your cart is empty" in response.content.decode()

    def test_pages_load_htmx_and_forms_use_it(self, shopper: Client) -> None:
        variant = f.VariantFactory.create(stock=5, product__slug="lamp")
        _add(shopper, variant, 1)
        cart_page = shopper.get("/cart/").content.decode()
        assert "/static/js/htmx.min.js" in cart_page
        assert f'hx-post="/cart/{variant.pk}/update/"' in cart_page
        assert f'hx-post="/cart/{variant.pk}/remove/"' in cart_page
        assert 'hx-post="/cart/add/"' in shopper.get("/products/lamp/").content.decode()


class TestCheckoutUsesTheCart:
    def test_checkout_sends_changes_back_to_the_cart_first(self, shopper: Client) -> None:
        variant = f.VariantFactory.create(stock=5, price_paisa=100_000, product__name="Kettle")
        _add(shopper, variant)
        Variant.objects.filter(pk=variant.pk).update(price_paisa=120_000)

        response = shopper.get("/checkout/", follow=True)

        assert response.redirect_chain == [("/cart/", 302)]
        assert (
            "The price of Kettle (Size: M) changed from ৳1,000 to ৳1,200."
            in response.content.decode()
        )
        # Seen it once; now checkout opens (at its first step, ORD-1).
        response = shopper.get("/checkout/", follow=True)
        assert response.redirect_chain == [("/checkout/address/", 302)]
        assert response.status_code == 200


class TestStores:
    def test_customer_cart_is_in_the_database(self, client: Client) -> None:
        user = f.UserFactory.create()
        client.force_login(user)
        variant = f.VariantFactory.create(stock=5, price_paisa=50_000)
        _add(client, variant, 2)
        item = CartItem.objects.get(cart__user=user)
        assert (item.variant_id, item.quantity, item.added_price_paisa) == (variant.pk, 2, 50_000)
        assert "cart" not in client.session

    def test_looking_at_an_empty_cart_creates_no_row(self, client: Client) -> None:
        client.force_login(f.UserFactory.create())
        client.get("/cart/")
        assert not Cart.objects.exists()

    def test_customers_only_see_their_own_cart(self, client: Client) -> None:
        other_item = f.CartItemFactory.create()
        client.force_login(f.UserFactory.create())
        assert _quantities(client) == {}
        assert CartItem.objects.filter(pk=other_item.pk).exists()

    def test_phase_1_session_format_is_still_read(self, client: Client) -> None:
        variant = f.VariantFactory.create(stock=5)
        session = client.session
        session["cart"] = {str(variant.pk): 2}  # the old {variant_id: quantity} shape
        session.save()
        assert _quantities(client) == {variant.pk: 2}
        assert _cart(client).warnings == []  # no known baseline → no price warning

    def test_service_clear_empties_both_kinds(self, client: Client) -> None:
        variant = f.VariantFactory.create(stock=5)
        user = f.UserFactory.create()
        db = services.CartService(services.DbCartStore(user.pk))
        db.add(variant_id=variant.pk, quantity=2)
        db.clear()
        assert db.view().lines == []
        assert not CartItem.objects.exists()
