"""Product page option buttons: pick a size/colour, then one quantity and one Add to cart.

Owner decision 2026-12-02: option buttons instead of one row (and one Add to cart) per variant.
"""

import re

import pytest
from django.test import Client

from apps.catalog.models import Variant
from tests import factories as f

pytestmark = pytest.mark.django_db

HTMX = {"HX-Request": "true"}


def _page(client: Client, slug: str = "flats") -> str:
    response = client.get(f"/products/{slug}/")
    assert response.status_code == 200
    return response.content.decode()


def _radios(body: str) -> list[str]:
    return re.findall(r'<input[^>]*type="radio"[^>]*>', body)


@pytest.fixture
def flats() -> list[Variant]:
    product = f.ProductFactory.create(slug="flats", name="Comfort Flats")
    return [
        f.VariantFactory.create(product=product, sku="F-36", attributes={"size": "36"}, stock=0),
        f.VariantFactory.create(product=product, sku="F-37", attributes={"size": "37"}, stock=3),
        f.VariantFactory.create(product=product, sku="F-38", attributes={"size": "38"}, stock=40),
    ]


class TestOptionButtons:
    def test_one_radio_per_option_in_stock_under_the_option_name(
        self, client: Client, flats: list[Variant]
    ) -> None:
        body = _page(client)
        out, low, plenty = flats

        assert '<legend class="option-picker__legend">Size</legend>' in body
        radios = _radios(body)
        assert len(radios) == 2
        assert f'name="variant_id" value="{low.pk}"' in body
        assert f'name="variant_id" value="{plenty.pk}"' in body
        # Out of stock: shown, but nothing to choose or post.
        assert f'name="variant_id" value="{out.pk}"' not in body
        assert "option-chip--out" in body

    def test_each_option_shows_its_value_price_and_stock_state(
        self, client: Client, flats: list[Variant]
    ) -> None:
        body = _page(client)

        for label in ("36", "37", "38"):
            assert f'<span class="option-chip__title">{label}</span>' in body
        assert "Only 3 left" in body
        assert "In stock" in body
        assert "Out of stock" in body
        assert body.count("৳1,250") >= 3

    def test_the_first_option_in_stock_starts_selected(
        self, client: Client, flats: list[Variant]
    ) -> None:
        body = _page(client)
        checked = [r for r in _radios(body) if " checked" in r]

        assert len(checked) == 1
        assert f'value="{flats[1].pk}"' in checked[0]

    def test_one_quantity_and_one_add_to_cart_for_the_whole_product(
        self, client: Client, flats: list[Variant]
    ) -> None:
        body = _page(client)

        assert body.count('name="quantity"') == 1
        assert body.count("Add to cart") == 1
        assert 'hx-target="#added"' in body
        assert 'hx-disabled-elt="find button"' in body

    def test_quantity_limits_per_option_for_the_script(
        self, client: Client, flats: list[Variant]
    ) -> None:
        body = _page(client)
        _, low, plenty = flats

        assert re.search(rf'value="{low.pk}"[^>]*data-max="3"', body)
        assert re.search(rf'value="{plenty.pk}"[^>]*data-max="10"', body)
        # The box starts with the selected option's limit (3 left).
        assert re.search(r'name="quantity"[^>]*max="3"', body, re.S)

    def test_radios_are_required_and_focusable(self, client: Client, flats: list[Variant]) -> None:
        for radio in _radios(_page(client)):
            assert " required" in radio
            assert 'class="visually-hidden"' in radio  # hidden visually, still in the tab order
            assert "disabled" not in radio

    def test_two_attributes_name_both(self, client: Client) -> None:
        product = f.ProductFactory.create(slug="tee")
        f.VariantFactory.create(product=product, attributes={"size": "M", "colour": "Black"})
        f.VariantFactory.create(product=product, attributes={"size": "L", "colour": "Black"})

        body = _page(client, "tee")

        assert '<legend class="option-picker__legend">Colour / Size</legend>' in body
        assert '<span class="option-chip__title">Black · M</span>' in body

    def test_choosing_an_option_adds_that_one(self, client: Client, flats: list[Variant]) -> None:
        plenty = flats[2]

        response = client.post("/cart/add/", {"variant_id": plenty.pk, "quantity": 2}, headers=HTMX)

        assert response.status_code == 200
        cart = client.get("/cart/").content.decode()
        assert "38" in cart
        assert 'value="2"' in cart


class TestNothingToChoose:
    def test_a_single_variant_without_options_has_no_picker(self, client: Client) -> None:
        variant = f.VariantFactory.create(product__slug="kettle", attributes={}, stock=7)

        body = _page(client, "kettle")

        assert "option-picker" not in body
        assert _radios(body) == []
        assert f'<input type="hidden" name="variant_id" value="{variant.pk}">' in body
        assert body.count("Add to cart") == 1

    def test_everything_out_of_stock_offers_no_add_to_cart(self, client: Client) -> None:
        product = f.ProductFactory.create(slug="sold-out")
        f.VariantFactory.create(product=product, attributes={"size": "S"}, stock=0)
        f.VariantFactory.create(product=product, attributes={"size": "M"}, stock=0)

        body = _page(client, "sold-out")

        assert _radios(body) == []
        assert "Add to cart" not in body
        assert 'name="variant_id"' not in body
        assert "Every option is out of stock right now." in body


class TestModelHelpers:
    def test_options_label_is_values_in_key_order(self) -> None:
        assert Variant(attributes={"size": "M", "colour": "Black"}).options_label == "Black · M"
        assert Variant(attributes={}).options_label == ""

    @pytest.mark.parametrize(("stock", "maximum"), [(0, 0), (3, 3), (10, 10), (25, 10)])
    def test_quantity_max(self, stock: int, maximum: int) -> None:
        assert Variant(stock=stock).quantity_max == maximum


def test_style_guide_shows_the_option_buttons(client: Client) -> None:
    client.force_login(f.UserFactory.create(role="staff"))

    body = client.get("/styleguide").content.decode()

    assert "Option buttons (product page)" in body
    assert body.count("option-chip__title") == 4
    assert "option-chip--out" in body
