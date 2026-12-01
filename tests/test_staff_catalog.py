"""ADM-5 on /staff/catalog/: categories (CAT-1 rule, delete only when empty), products, variants,
stock adjustments (INV-4) and the taka price field. Every change is in the action log (ADM-4)."""

import pytest
from django.test import Client

from apps.accounts.models import User
from apps.catalog.models import Category, Product, Variant
from apps.inventory.models import StockAdjustment
from apps.staff.catalog_forms import TakaField, taka_text
from apps.staff.models import StaffAction
from tests import factories as f

pytestmark = pytest.mark.django_db

HTMX = {"HX-Request": "true"}


@pytest.fixture
def staff() -> Client:
    client = Client()
    client.force_login(f.UserFactory.create(role=User.Role.STAFF, email="clerk@example.com"))
    return client


def _log(action: str) -> StaffAction:
    return StaffAction.objects.get(action=action)


def _variant_form(**overrides: str) -> dict[str, str]:
    return {
        "sku": "TEE-M",
        "size": "M",
        "colour": "Blue",
        "price": "1,250",
        "compare_at_price": "",
        **overrides,
    }


# ---------------------------------------------------------------------------- price field
class TestTakaField:
    @pytest.mark.parametrize(
        ("text", "paisa"),
        [
            ("1250", 125_000),
            ("1,250", 125_000),
            ("৳1,250", 125_000),
            (" 1250.5 ", 125_050),
            ("1250.05", 125_005),
            ("0.01", 1),
        ],
    )
    def test_parses_taka_into_paisa(self, text: str, paisa: int) -> None:
        assert TakaField().clean(text) == paisa

    @pytest.mark.parametrize("text", ["12.345", "-5", "1e3", "abc", "1.2.3", "0", "0.00"])
    def test_refuses_anything_else(self, text: str) -> None:
        with pytest.raises(Exception):  # noqa: B017 — django ValidationError
            TakaField().clean(text)

    def test_optional_and_empty_is_none(self) -> None:
        assert TakaField(required=False).clean("") is None

    @pytest.mark.parametrize(
        ("paisa", "text"), [(125_000, "1250"), (125_050, "1250.50"), (5, "0.05")]
    )
    def test_shows_paisa_as_taka(self, paisa: int, text: str) -> None:
        assert taka_text(paisa) == text


# ---------------------------------------------------------------------------- categories
class TestCategories:
    def test_list_shows_the_tree_with_counts(self, staff: Client) -> None:
        parent = f.CategoryFactory.create(name="Clothing", slug="clothing")
        child = f.CategoryFactory.create(name="Shirts", slug="shirts", parent=parent)
        f.ProductFactory.create(category=child, is_active=False)

        body = staff.get("/staff/catalog/categories/").content.decode()

        assert body.index('data-category="clothing"') < body.index('data-category="shirts"')
        assert "Clothing " + chr(0x203A) in body  # the parent name and its arrow

    def test_create_makes_the_slug_from_the_name(self, staff: Client) -> None:
        response = staff.post("/staff/catalog/categories/new/", {"name": "Home & Kitchen"})

        assert response.status_code == 302
        category = Category.objects.get(slug="home-kitchen")
        entry = _log("catalog.category.create")
        assert (entry.object_id, entry.actor_email) == (str(category.pk), "clerk@example.com")

    def test_create_a_subcategory(self, staff: Client) -> None:
        parent = f.CategoryFactory.create()

        staff.post(
            "/staff/catalog/categories/new/",
            {"name": "Phones", "slug": "phones", "parent": parent.pk},
        )

        assert Category.objects.get(slug="phones").parent == parent

    def test_only_top_level_categories_are_offered_as_parents(self, staff: Client) -> None:
        parent = f.CategoryFactory.create(name="Electronics")
        f.CategoryFactory.create(name="Phones", parent=parent)

        form = staff.get("/staff/catalog/categories/new/").context["form"]

        assert [label for _, label in form.fields["parent"].choices] == [
            "None (top level)",
            "Electronics",
        ]

    def test_a_third_level_is_refused(self, staff: Client) -> None:
        parent = f.CategoryFactory.create()
        child = f.CategoryFactory.create(parent=parent)

        # Not offered in the menu, but a crafted POST must still fail (CAT-1 in the service).
        response = staff.post(
            "/staff/catalog/categories/new/", {"name": "Deep", "slug": "deep", "parent": child.pk}
        )

        assert response.status_code == 400
        assert not Category.objects.filter(slug="deep").exists()
        assert not StaffAction.objects.exists()

    def test_a_category_with_children_cant_move_under_another(self, staff: Client) -> None:
        parent = f.CategoryFactory.create(slug="a")
        f.CategoryFactory.create(parent=parent)
        other = f.CategoryFactory.create(slug="b")

        response = staff.post(
            f"/staff/catalog/categories/{parent.pk}/",
            {"name": parent.name, "slug": "a", "parent": other.pk},
        )

        assert response.status_code == 400
        assert "must stay top-level" in response.content.decode()
        parent.refresh_from_db()
        assert parent.parent is None

    def test_edit_logs_what_changed(self, staff: Client) -> None:
        category = f.CategoryFactory.create(name="Shoos", slug="shoes")

        staff.post(f"/staff/catalog/categories/{category.pk}/", {"name": "Shoes", "slug": "shoes"})

        category.refresh_from_db()
        assert category.name == "Shoes"
        assert _log("catalog.category.update").detail == {"changes": {"name": ["Shoos", "Shoes"]}}

    def test_saving_without_changes_logs_nothing(self, staff: Client) -> None:
        category = f.CategoryFactory.create(name="Shoes", slug="shoes")

        response = staff.post(
            f"/staff/catalog/categories/{category.pk}/",
            {"name": "Shoes", "slug": "shoes"},
            follow=True,
        )

        assert "Nothing changed." in response.content.decode()
        assert not StaffAction.objects.exists()

    def test_duplicate_slug_is_shown_on_the_field(self, staff: Client) -> None:
        f.CategoryFactory.create(slug="taken")

        response = staff.post("/staff/catalog/categories/new/", {"name": "X", "slug": "taken"})

        assert response.status_code == 400
        assert "slug" in response.context["form"].errors

    def test_an_empty_category_is_deleted(self, staff: Client) -> None:
        category = f.CategoryFactory.create(name="Old")

        response = staff.post(f"/staff/catalog/categories/{category.pk}/delete/")

        assert response.status_code == 302
        assert not Category.objects.filter(pk=category.pk).exists()
        assert _log("catalog.category.delete").object_repr == "Old"

    @pytest.mark.parametrize("contents", ["inactive product", "subcategory"])
    def test_a_category_with_contents_isnt_deleted(self, staff: Client, contents: str) -> None:
        category = f.CategoryFactory.create()
        if contents == "subcategory":
            f.CategoryFactory.create(parent=category)
        else:
            f.ProductFactory.create(category=category, is_active=False)

        response = staff.post(f"/staff/catalog/categories/{category.pk}/delete/", follow=True)

        assert "Not deleted" in response.content.decode()
        assert Category.objects.filter(pk=category.pk).exists()
        assert not StaffAction.objects.exists()

    def test_delete_button_only_for_an_empty_category(self, staff: Client) -> None:
        empty = f.CategoryFactory.create()
        full = f.CategoryFactory.create()
        f.ProductFactory.create(category=full)

        assert (
            "Delete category"
            in staff.get(f"/staff/catalog/categories/{empty.pk}/").content.decode()
        )
        assert (
            "can't be deleted"
            in staff.get(f"/staff/catalog/categories/{full.pk}/").content.decode()
        )

    def test_unknown_category_is_404(self, staff: Client) -> None:
        assert staff.get("/staff/catalog/categories/999999/").status_code == 404
        assert staff.post("/staff/catalog/categories/999999/delete/").status_code == 404

    def test_delete_needs_post(self, staff: Client) -> None:
        category = f.CategoryFactory.create()

        assert staff.get(f"/staff/catalog/categories/{category.pk}/delete/").status_code == 405


# ---------------------------------------------------------------------------- products
class TestProductList:
    def test_lists_active_and_inactive_products(self, staff: Client) -> None:
        f.VariantFactory.create(product__name="Lamp", product__slug="lamp")
        f.ProductFactory.create(name="Old Chair", slug="old-chair", is_active=False)

        body = staff.get("/staff/catalog/products/").content.decode()

        assert "Lamp" in body and "Old Chair" in body
        assert "Hidden: no active variant" not in body  # the inactive one says Inactive instead

    def test_flags_an_active_product_customers_cant_see(self, staff: Client) -> None:
        f.ProductFactory.create(name="Bare", slug="bare")

        assert "Hidden: no active variant" in staff.get("/staff/catalog/products/").content.decode()

    @pytest.mark.parametrize(
        ("query", "found"), [("lamp", True), ("LMP-RED", True), ("chair", False)]
    )
    def test_search_by_name_slug_or_sku(self, staff: Client, query: str, found: bool) -> None:
        f.VariantFactory.create(
            product__name="Desk Lamp", product__slug="desk-lamp", sku="LMP-RED-1"
        )

        products = staff.get("/staff/catalog/products/", {"q": query}).context["products"]

        assert bool(list(products)) is found

    def test_search_by_sku_lists_a_product_once(self, staff: Client) -> None:
        product = f.ProductFactory.create()
        f.VariantFactory.create(product=product, sku="DUP-1")
        f.VariantFactory.create(product=product, sku="DUP-2")

        products = staff.get("/staff/catalog/products/", {"q": "DUP"}).context["products"]

        assert [p.pk for p in products] == [product.pk]

    def test_filter_by_category_includes_subcategories(self, staff: Client) -> None:
        parent = f.CategoryFactory.create()
        inside = f.ProductFactory.create(category=f.CategoryFactory.create(parent=parent))
        f.ProductFactory.create()

        products = staff.get("/staff/catalog/products/", {"category": parent.pk}).context[
            "products"
        ]

        assert [p.pk for p in products] == [inside.pk]

    @pytest.mark.parametrize(("status", "expected"), [("active", "On"), ("inactive", "Off")])
    def test_filter_by_status(self, staff: Client, status: str, expected: str) -> None:
        f.ProductFactory.create(name="On")
        f.ProductFactory.create(name="Off", is_active=False)

        products = staff.get("/staff/catalog/products/", {"status": status}).context["products"]

        assert [p.name for p in products] == [expected]

    def test_htmx_gets_only_the_results(self, staff: Client) -> None:
        f.ProductFactory.create(name="Kettle")

        response = staff.get("/staff/catalog/products/", {"q": "kettle"}, headers=HTMX)

        body = response.content.decode()
        assert "<html" not in body and "Kettle" in body
        assert "HX-Request" in response["Vary"]

    def test_query_count_doesnt_grow_with_products(
        self, staff: Client, django_assert_max_num_queries: object
    ) -> None:
        for _ in range(5):
            f.ProductImageFactory.create(product=f.VariantFactory.create().product)
        staff.get("/staff/catalog/products/")  # warm up the session and user

        with django_assert_max_num_queries(10):  # type: ignore[operator]
            staff.get("/staff/catalog/products/")


class TestProducts:
    def test_create(self, staff: Client) -> None:
        category = f.CategoryFactory.create()

        response = staff.post(
            "/staff/catalog/products/new/",
            {
                "name": "Cotton Tee",
                "description": "Soft.",
                "category": category.pk,
                "is_active": "on",
            },
        )

        product = Product.objects.get(slug="cotton-tee")
        assert response["Location"] == f"/staff/catalog/products/{product.pk}/"
        assert (product.category, product.is_active) == (category, True)
        assert _log("catalog.product.create").object_repr == "Cotton Tee"

    def test_create_needs_a_category(self, staff: Client) -> None:
        response = staff.post("/staff/catalog/products/new/", {"name": "Tee"})

        assert response.status_code == 400
        assert not Product.objects.exists()

    def test_edit_logs_changes(self, staff: Client) -> None:
        product = f.ProductFactory.create(name="Tee", slug="tee", description="Old")
        other = f.CategoryFactory.create()

        staff.post(
            f"/staff/catalog/products/{product.pk}/",
            {
                "name": "Tee",
                "slug": "tee-shirt",
                "description": "New",
                "category": other.pk,
                "is_active": "on",
            },
        )

        product.refresh_from_db()
        assert (product.slug, product.description, product.category) == ("tee-shirt", "New", other)
        changes = _log("catalog.product.update").detail["changes"]
        assert set(changes) == {"slug", "description", "category_id"}
        assert changes["slug"] == ["tee", "tee-shirt"]

    def test_duplicate_slug_is_refused(self, staff: Client) -> None:
        f.ProductFactory.create(slug="taken")
        product = f.ProductFactory.create(slug="mine")

        response = staff.post(
            f"/staff/catalog/products/{product.pk}/",
            {"name": "X", "slug": "taken", "category": product.category_id, "is_active": "on"},
        )

        assert response.status_code == 400
        assert "slug" in response.context["form"].errors
        product.refresh_from_db()
        assert product.slug == "mine"

    def test_page_shows_all_variants_and_stock(self, staff: Client) -> None:
        product = f.ProductFactory.create()
        f.VariantFactory.create(product=product, sku="A-1", stock=7)
        f.VariantFactory.create(product=product, sku="A-2", is_active=False)

        body = staff.get(f"/staff/catalog/products/{product.pk}/").content.decode()

        assert 'data-variant="A-1"' in body and 'data-variant="A-2"' in body
        assert "Reactivate" in body

    def test_deactivate_and_reactivate(self, staff: Client, client: Client) -> None:
        product = f.VariantFactory.create(product__slug="mug").product

        staff.post(f"/staff/catalog/products/{product.pk}/deactivate/")
        assert client.get("/products/mug/").status_code == 404
        staff.post(f"/staff/catalog/products/{product.pk}/activate/")
        assert client.get("/products/mug/").status_code == 200

        actions = list(StaffAction.objects.order_by("pk").values_list("action", flat=True))
        assert actions == ["catalog.product.deactivate", "catalog.product.activate"]
        assert Product.objects.filter(pk=product.pk).exists()  # never deleted

    def test_deactivating_twice_logs_once(self, staff: Client) -> None:
        product = f.ProductFactory.create()

        staff.post(f"/staff/catalog/products/{product.pk}/deactivate/")
        response = staff.post(f"/staff/catalog/products/{product.pk}/deactivate/", follow=True)

        assert "someone already did that" in response.content.decode()
        assert StaffAction.objects.count() == 1

    def test_unknown_action_is_404(self, staff: Client) -> None:
        product = f.ProductFactory.create()

        assert staff.post(f"/staff/catalog/products/{product.pk}/delete/").status_code == 404


# ---------------------------------------------------------------------------- variants
class TestVariants:
    def test_create_starts_with_no_stock(self, staff: Client) -> None:
        product = f.ProductFactory.create()

        response = staff.post(
            f"/staff/catalog/products/{product.pk}/variants/new/",
            _variant_form(compare_at_price="1500"),
        )

        variant = Variant.objects.get(sku="TEE-M")
        assert response["Location"] == f"/staff/catalog/variants/{variant.pk}/"
        assert variant.attributes == {"size": "M", "colour": "Blue"}
        assert (variant.price_paisa, variant.compare_at_price_paisa, variant.stock) == (
            125_000,
            150_000,
            0,
        )
        assert _log("catalog.variant.create").detail["price_paisa"] == 125_000

    def test_compare_at_not_above_price_is_refused(self, staff: Client) -> None:
        product = f.ProductFactory.create()

        response = staff.post(
            f"/staff/catalog/products/{product.pk}/variants/new/",
            _variant_form(compare_at_price="1250"),
        )

        assert response.status_code == 400
        assert "compare_at_price" in response.context["form"].errors
        assert not Variant.objects.exists()

    def test_duplicate_sku_is_refused(self, staff: Client) -> None:
        f.VariantFactory.create(sku="TEE-M")
        product = f.ProductFactory.create()

        response = staff.post(
            f"/staff/catalog/products/{product.pk}/variants/new/", _variant_form()
        )

        assert response.status_code == 400
        assert "sku" in response.context["form"].errors

    def test_edit_price_logs_old_and_new(self, staff: Client) -> None:
        variant = f.VariantFactory.create(sku="TEE-M", attributes={"size": "M", "colour": "Blue"})

        staff.post(f"/staff/catalog/variants/{variant.pk}/", _variant_form(price="999.50"))

        variant.refresh_from_db()
        assert variant.price_paisa == 99_950
        assert _log("catalog.variant.update").detail == {
            "changes": {"price_paisa": [125_000, 99_950]}
        }

    def test_edit_keeps_other_attributes_and_never_touches_stock(self, staff: Client) -> None:
        variant = f.VariantFactory.create(
            sku="PH-1", attributes={"storage": "128 GB", "colour": "Black"}, stock=4
        )
        Variant.objects.filter(pk=variant.pk).update(stock=9)  # e.g. a checkout meanwhile

        staff.post(
            f"/staff/catalog/variants/{variant.pk}/",
            _variant_form(sku="PH-1", size="", colour="White"),
        )

        variant.refresh_from_db()
        assert variant.attributes == {"storage": "128 GB", "colour": "White"}
        assert variant.stock == 9

    def test_edit_form_shows_the_current_values(self, staff: Client) -> None:
        variant = f.VariantFactory.create(price_paisa=125_050, compare_at_price_paisa=150_000)

        body = staff.get(f"/staff/catalog/variants/{variant.pk}/").content.decode()

        assert 'value="1250.50"' in body and 'value="1500"' in body

    def test_deactivate_from_the_product_page_returns_there(self, staff: Client) -> None:
        variant = f.VariantFactory.create()

        response = staff.post(
            f"/staff/catalog/variants/{variant.pk}/deactivate/", {"next": "product"}
        )

        assert response["Location"] == f"/staff/catalog/products/{variant.product_id}/"
        variant.refresh_from_db()
        assert not variant.is_active
        assert _log("catalog.variant.deactivate").object_repr == variant.sku


class TestStock:
    def test_adjust_adds_with_a_reason(self, staff: Client) -> None:
        variant = f.VariantFactory.create(stock=0)

        response = staff.post(
            f"/staff/catalog/variants/{variant.pk}/stock/", {"change": "20", "reason": "Delivery"}
        )

        assert response.status_code == 302
        variant.refresh_from_db()
        assert variant.stock == 20
        adjustment = StockAdjustment.objects.get()
        assert (adjustment.delta, adjustment.reason, adjustment.actor) == (
            20,
            "Delivery",
            "clerk@example.com",
        )
        assert _log("inventory.adjust").detail == {"delta": 20, "reason": "Delivery"}

    def test_remove_more_than_in_stock_is_refused(self, staff: Client) -> None:
        variant = f.VariantFactory.create(stock=3)

        response = staff.post(
            f"/staff/catalog/variants/{variant.pk}/stock/", {"change": "-5", "reason": "Damaged"}
        )

        assert response.status_code == 400
        assert "Only 3 in stock" in response.content.decode()
        variant.refresh_from_db()
        assert variant.stock == 3
        assert not StockAdjustment.objects.exists() and not StaffAction.objects.exists()

    @pytest.mark.parametrize(
        "data", [{"change": "0", "reason": "x"}, {"change": "5", "reason": ""}]
    )
    def test_needs_a_non_zero_change_and_a_reason(
        self, staff: Client, data: dict[str, str]
    ) -> None:
        variant = f.VariantFactory.create(stock=3)

        assert staff.post(f"/staff/catalog/variants/{variant.pk}/stock/", data).status_code == 400
        assert not StockAdjustment.objects.exists()

    def test_variant_page_has_no_stock_number_field(self, staff: Client) -> None:
        variant = f.VariantFactory.create()

        form = staff.get(f"/staff/catalog/variants/{variant.pk}/").context["form"]

        assert "stock" not in form.fields  # INV-4: only the adjustment form changes stock

    def test_recent_changes_are_listed(self, staff: Client) -> None:
        variant = f.VariantFactory.create(stock=0)
        staff.post(
            f"/staff/catalog/variants/{variant.pk}/stock/", {"change": "4", "reason": "Recount"}
        )

        body = staff.get(f"/staff/catalog/variants/{variant.pk}/").content.decode()

        assert "Recount" in body and "+4" in body
