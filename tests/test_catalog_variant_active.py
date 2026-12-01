"""ADM-5: a deactivated variant behaves like a deactivated product. It's hidden from customers,
can't be added to a cart or ordered, and the cart check removes it. A product with no active
variant is hidden like an inactive product (owner decision, Phase 10)."""

import pytest
from django.test import Client

from apps.catalog import selectors
from apps.catalog.models import Variant
from apps.orders import services as orders_services
from tests import factories as f

pytestmark = pytest.mark.django_db

CONTACT = orders_services.Contact(email="guest@example.com", phone="01711000000")
ADDRESS = {"name": "Rahim", "address_line": "Road 1", "area": "Mirpur", "district": "Dhaka"}


def _two_variants() -> tuple[Variant, Variant]:
    product = f.ProductFactory.create(name="Linen Shirt", slug="linen-shirt")
    shown = f.VariantFactory.create(
        product=product, sku="LIN-M", attributes={"size": "M"}, price_paisa=200_000
    )
    hidden = f.VariantFactory.create(
        product=product,
        sku="LIN-L",
        attributes={"size": "L"},
        price_paisa=90_000,
        is_active=False,
    )
    return shown, hidden


class TestCustomerPages:
    def test_product_page_lists_only_active_variants(self, client: Client) -> None:
        shown, hidden = _two_variants()

        body = client.get("/products/linen-shirt/").content.decode()

        assert f'name="variant_id" value="{shown.pk}"' in body
        assert f'value="{hidden.pk}"' not in body
        assert "Size: L" not in body

    def test_list_price_and_sort_ignore_inactive_variants(self) -> None:
        _two_variants()

        product = selectors.product_list(selectors.ProductFilters()).get(slug="linen-shirt")
        assert getattr(product, "min_price_paisa") == 200_000  # noqa: B009 (annotation)  # not the inactive ৳900 one

    def test_price_filter_ignores_inactive_variants(self) -> None:
        _two_variants()

        cheap = selectors.ProductFilters(max_price_paisa=100_000)
        assert not selectors.product_list(cheap).filter(slug="linen-shirt").exists()

    def test_in_stock_filter_ignores_inactive_variants(self) -> None:
        shown, _ = _two_variants()
        Variant.objects.filter(pk=shown.pk).update(stock=0)  # only the inactive one has stock

        in_stock = selectors.ProductFilters(in_stock=True)
        assert not selectors.product_list(in_stock).filter(slug="linen-shirt").exists()
        product = selectors.product_for_customer("linen-shirt")
        assert product is not None and not product.in_stock

    def test_product_with_only_inactive_variants_is_hidden(self, client: Client) -> None:
        f.VariantFactory.create(product__slug="gone", product__name="Gone Lamp", is_active=False)

        assert client.get("/products/gone/").status_code == 404
        assert "Gone Lamp" not in client.get("/").content.decode()

    def test_product_without_variants_is_hidden(self, client: Client) -> None:
        f.ProductFactory.create(slug="empty", name="Empty Box")

        assert client.get("/products/empty/").status_code == 404
        assert "Empty Box" not in client.get("/").content.decode()

    def test_reactivated_variant_shows_again(self, client: Client) -> None:
        variant = f.VariantFactory.create(product__slug="back", is_active=False)
        assert client.get("/products/back/").status_code == 404

        Variant.objects.filter(pk=variant.pk).update(is_active=True)

        assert client.get("/products/back/").status_code == 200


class TestCartAndOrders:
    def test_snapshot_says_unavailable(self) -> None:
        _, hidden = _two_variants()

        assert not selectors.variant_snapshots([hidden.pk])[hidden.pk].is_available

    def test_cant_be_added_to_the_cart(self, client: Client) -> None:
        _, hidden = _two_variants()

        response = client.post("/cart/add/", {"variant_id": hidden.pk, "quantity": 1}, follow=True)

        assert "no longer available" in response.content.decode()
        assert client.get("/cart/").context["cart"].lines == []

    def test_cart_check_removes_a_line_deactivated_later(self, client: Client) -> None:
        shown, _ = _two_variants()
        client.post("/cart/add/", {"variant_id": shown.pk, "quantity": 1})

        Variant.objects.filter(pk=shown.pk).update(is_active=False)
        body = client.get("/cart/").content.decode()

        assert "Linen Shirt (Size: M) is no longer available and was removed" in body
        assert client.get("/cart/").context["cart"].lines == []

    def test_cant_be_ordered(self) -> None:
        _, hidden = _two_variants()

        with pytest.raises(orders_services.LinesUnavailable) as exc:
            orders_services.place_order(
                lines=[(hidden.pk, 1)], contact=CONTACT, shipping_address=ADDRESS, zone="dhaka"
            )
        assert exc.value.variant_ids == [hidden.pk]
        hidden.refresh_from_db()
        assert hidden.stock == 10  # nothing reserved


class TestCompareAtRule:
    @pytest.mark.parametrize("compare_at", [125_000, 100_000])
    def test_compare_at_must_be_higher_than_the_price(self, compare_at: int) -> None:
        variant = f.VariantFactory.build(price_paisa=125_000, compare_at_price_paisa=compare_at)

        with pytest.raises(Exception, match="compare-at price must be higher"):
            variant.clean()

    def test_empty_or_higher_compare_at_is_fine(self) -> None:
        f.VariantFactory.build(price_paisa=125_000, compare_at_price_paisa=None).clean()
        f.VariantFactory.build(price_paisa=125_000, compare_at_price_paisa=150_000).clean()
