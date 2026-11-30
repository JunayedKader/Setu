"""Catalog rules and customer pages: CAT-1, CAT-2, CAT-3, CAT-5 and the SPEC §3.2 acceptance."""

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.catalog import services
from apps.catalog.models import Category, Variant
from apps.orders import services as order_services
from apps.orders.models import OrderItem
from tests import factories as f

pytestmark = pytest.mark.django_db


class TestCategoryDepth:
    """CAT-1: at most two levels."""

    def test_two_levels_are_fine(self) -> None:
        top = services.create_category(name="Electronics", slug="electronics")
        child = services.create_category(name="Phones", slug="phones", parent_id=top.pk)
        assert child.parent == top

    def test_a_third_level_is_rejected(self) -> None:
        top = services.create_category(name="Electronics", slug="electronics")
        child = services.create_category(name="Phones", slug="phones", parent_id=top.pk)
        with pytest.raises(ValidationError, match="at most 2 levels"):
            services.create_category(name="Android", slug="android", parent_id=child.pk)
        assert not Category.objects.filter(slug="android").exists()

    def test_a_category_with_children_cannot_move_under_another(self) -> None:
        top = services.create_category(name="Electronics", slug="electronics")
        services.create_category(name="Phones", slug="phones", parent_id=top.pk)
        other = services.create_category(name="Gadgets", slug="gadgets")
        top.parent = other
        with pytest.raises(ValidationError, match="must stay top-level"):
            top.full_clean()

    def test_a_category_cannot_be_its_own_parent(self) -> None:
        top = services.create_category(name="Electronics", slug="electronics")
        top.parent_id = top.pk
        with pytest.raises(ValidationError):
            top.full_clean()


class TestAvailability:
    """CAT-5: "In stock", "Only N left" (N ≤ 5), "Out of stock"."""

    @pytest.mark.parametrize(
        ("stock", "label"),
        [(50, "In stock"), (6, "In stock"), (5, "Only 5 left"), (1, "Only 1 left"),
         (0, "Out of stock")],
    )  # fmt: skip
    def test_labels(self, stock: int, label: str) -> None:
        assert Variant(stock=stock).availability_label == label

    def test_product_page_shows_labels_and_hides_add_to_cart_when_out(self, client: Client) -> None:
        product = f.ProductFactory.create(slug="tee")
        f.VariantFactory.create(product=product, sku="TEE-M", stock=3)
        out = f.VariantFactory.create(product=product, sku="TEE-L", stock=0)
        body = client.get("/products/tee/").content.decode()
        assert "Only 3 left" in body
        assert "Out of stock" in body
        assert f'name="variant_id" value="{out.pk}"' not in body

    def test_sale_price_shows_the_compare_at_price_struck_through(self, client: Client) -> None:
        f.VariantFactory.create(
            product__slug="tee", price_paisa=69_000, compare_at_price_paisa=85_000
        )
        body = client.get("/products/tee/").content.decode()
        assert "<s>৳850</s>" in body
        assert "<strong>৳690</strong>" in body


class TestAcceptance:
    """SPEC §3.2 acceptance criteria."""

    def test_inactive_product_is_404_but_stays_in_order_history(self) -> None:
        variant = f.VariantFactory.create(product__slug="old", product__name="Old Phone", stock=5)
        order = order_services.place_order(
            lines=[(variant.pk, 1)],
            contact=order_services.Contact(email="a@example.com", phone="01711000000"),
            shipping_address={"name": "A"},
            zone="dhaka",
        )
        product = variant.product
        product.is_active = False
        product.save()

        assert Client().get("/products/old/").status_code == 404
        item = OrderItem.objects.get(order=order)
        assert (item.product_name, item.sku) == ("Old Phone", variant.sku)

    def test_inactive_product_is_not_listed(self, client: Client) -> None:
        f.VariantFactory.create(product__name="Hidden Phone", product__is_active=False)
        assert "Hidden Phone" not in client.get("/").content.decode()

    def test_out_of_stock_variant_cannot_be_added_to_the_cart(self, client: Client) -> None:
        variant = f.VariantFactory.create(stock=0)
        response = client.post("/cart/add/", {"variant_id": variant.pk, "quantity": 1}, follow=True)
        assert "out of stock" in response.content.decode()
        assert client.session.get("cart", {}) == {}


class TestImages:
    """CAT-2: images are ordered; the lowest position is primary."""

    def test_primary_image_is_the_lowest_position(self) -> None:
        product = f.ProductFactory.create()
        f.ProductImageFactory.create(product=product, position=2, alt_text="back")
        f.ProductImageFactory.create(product=product, position=0, alt_text="front")
        assert product.primary_image is not None
        assert product.primary_image.alt_text == "front"

    def test_detail_page_shows_images_in_order(self, client: Client) -> None:
        product = f.ProductFactory.create(slug="tee")
        f.VariantFactory.create(product=product)
        f.ProductImageFactory.create(product=product, position=1, alt_text="Side view")
        f.ProductImageFactory.create(product=product, position=0, alt_text="Front view")
        body = client.get("/products/tee/").content.decode()
        assert body.index("Front view") < body.index("Side view")


class TestNoNPlusOne:
    """List and detail pages run the same number of queries however much data there is."""

    @staticmethod
    def _make_products(count: int, category: Category) -> None:
        for _ in range(count):
            product = f.ProductFactory.create(category=category)
            f.VariantFactory.create(product=product)
            f.VariantFactory.create(product=product, stock=0)
            f.ProductImageFactory.create(product=product)

    def _queries(self, client: Client, url: str) -> int:
        with CaptureQueriesContext(connection) as ctx:
            assert client.get(url).status_code == 200
        return len(ctx.captured_queries)

    def test_product_list(self, client: Client) -> None:
        category = f.CategoryFactory.create(slug="phones")
        self._make_products(2, category)
        few = self._queries(client, "/?category=phones&in_stock=on&sort=price_asc")
        self._make_products(20, category)
        many = self._queries(client, "/?category=phones&in_stock=on&sort=price_asc")
        assert few == many
        assert many <= 8

    def test_product_detail(self, client: Client) -> None:
        product = f.ProductFactory.create(slug="tee")
        f.VariantFactory.create(product=product)
        f.ProductImageFactory.create(product=product)
        few = self._queries(client, "/products/tee/")
        for _ in range(6):
            f.VariantFactory.create(product=product)
            f.ProductImageFactory.create(product=product)
        many = self._queries(client, "/products/tee/")
        assert few == many
        assert many <= 5
