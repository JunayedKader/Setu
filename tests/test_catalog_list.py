"""CAT-4 filters, sorting, pagination and CAT-6 full-text search."""

import pytest
from django.test import Client

from apps.catalog import selectors
from apps.catalog.models import Product
from apps.catalog.selectors import ProductFilters
from tests import factories as f

pytestmark = pytest.mark.django_db


def _slugs(filters: ProductFilters) -> list[str]:
    return [p.slug for p in selectors.product_list(filters)]


def _product(slug: str, *prices_and_stock: tuple[int, int], **kwargs: object) -> Product:
    product = f.ProductFactory.create(slug=slug, **kwargs)
    for price, stock in prices_and_stock:
        f.VariantFactory.create(product=product, price_paisa=price, stock=stock)
    return product


class TestCategoryFilter:
    def test_subcategory_shows_only_its_products(self) -> None:
        top = f.CategoryFactory.create(slug="electronics")
        phones = f.CategoryFactory.create(slug="phones", parent=top)
        audio = f.CategoryFactory.create(slug="audio", parent=top)
        _product("phone", (100_000, 1), category=phones)
        _product("speaker", (100_000, 1), category=audio)
        assert _slugs(ProductFilters(category_slug="phones")) == ["phone"]

    def test_top_level_includes_its_subcategories(self) -> None:
        top = f.CategoryFactory.create(slug="electronics")
        phones = f.CategoryFactory.create(slug="phones", parent=top)
        _product("phone", (100_000, 1), category=phones)
        _product("cable", (10_000, 1), category=top)
        _product("shirt", (10_000, 1), category=f.CategoryFactory.create(slug="fashion"))
        assert sorted(_slugs(ProductFilters(category_slug="electronics"))) == ["cable", "phone"]

    def test_unknown_category_lists_nothing(self) -> None:
        _product("phone", (100_000, 1))
        assert _slugs(ProductFilters(category_slug="nope")) == []


class TestPriceAndStockFilters:
    def test_price_range_matches_any_variant(self) -> None:
        _product("cheap", (50_000, 1))
        _product("mixed", (50_000, 1), (250_000, 1))  # one variant in range is enough
        _product("dear", (500_000, 1))
        result = _slugs(ProductFilters(min_price_paisa=200_000, max_price_paisa=300_000))
        assert result == ["mixed"]

    def test_range_bounds_are_inclusive(self) -> None:
        _product("edge", (100_000, 1))
        assert _slugs(ProductFilters(min_price_paisa=100_000, max_price_paisa=100_000)) == ["edge"]

    def test_in_stock_needs_one_variant_with_stock(self) -> None:
        _product("some", (100_000, 0), (100_000, 2))
        _product("none", (100_000, 0))
        assert _slugs(ProductFilters(in_stock=True)) == ["some"]

    def test_price_and_stock_must_hold_for_the_same_variant(self) -> None:
        # The in-range variant is sold out; the in-stock one is out of range: no match.
        _product("split", (50_000, 0), (500_000, 3))
        filters = ProductFilters(max_price_paisa=100_000, in_stock=True)
        assert _slugs(filters) == []

    def test_a_product_with_two_matching_variants_is_listed_once(self) -> None:
        _product("twice", (50_000, 1), (60_000, 1))
        assert _slugs(ProductFilters(max_price_paisa=100_000, in_stock=True)) == ["twice"]


class TestSorting:
    def test_newest_first_by_default(self) -> None:
        _product("first", (100_000, 1))
        _product("second", (100_000, 1))
        assert _slugs(ProductFilters()) == ["second", "first"]

    def test_price_sorts_use_the_lowest_variant_price(self) -> None:
        _product("mid", (200_000, 1))
        _product("low-from", (50_000, 1), (900_000, 1))  # lowest price 50,000
        _product("high", (300_000, 1))
        assert _slugs(ProductFilters(sort="price_asc")) == ["low-from", "mid", "high"]
        assert _slugs(ProductFilters(sort="price_desc")) == ["high", "mid", "low-from"]


class TestSearch:
    """CAT-6: Postgres full-text search on name and description."""

    def test_matches_name_and_description_with_stemming(self) -> None:
        _product("a", (1, 1), name="Rugged Phone", description="Tough.")
        _product("b", (1, 1), name="Speaker", description="Pairs with any of your phones.")
        _product("c", (1, 1), name="Kettle", description="Boils water.")
        # "phones" and "phone" share the stem "phone".
        assert sorted(_slugs(ProductFilters(query="phones"))) == ["a", "b"]

    def test_name_matches_rank_above_description_matches(self) -> None:
        _product("desc", (1, 1), name="Speaker", description="Works with any phone.")
        _product("name", (1, 1), name="Phone", description="A device.")
        assert _slugs(ProductFilters(query="phone", sort="relevance")) == ["name", "desc"]

    def test_web_search_syntax(self) -> None:
        _product("a", (1, 1), name="Wireless Earbuds")
        _product("b", (1, 1), name="Wired Earphones")
        assert _slugs(ProductFilters(query="earbuds OR earphones -wired")) == ["a"]

    def test_search_combines_with_filters(self) -> None:
        _product("cheap", (50_000, 1), name="Phone Lite")
        _product("dear", (900_000, 1), name="Phone Pro")
        assert _slugs(ProductFilters(query="phone", max_price_paisa=100_000)) == ["cheap"]

    def test_no_match(self) -> None:
        _product("a", (1, 1), name="Kettle")
        assert _slugs(ProductFilters(query="bicycle")) == []

    def test_search_vector_follows_edits(self) -> None:
        product = _product("a", (1, 1), name="Kettle")
        product.name = "Toaster"
        product.save()
        assert _slugs(ProductFilters(query="toaster")) == ["a"]
        assert _slugs(ProductFilters(query="kettle")) == []


class TestListPage:
    def test_paginates_24_per_page(self, client: Client) -> None:
        for i in range(selectors.PAGE_SIZE + 1):
            _product(f"p{i:02d}", (100_000, 1))
        first = client.get("/")
        assert len(first.context["products"]) == 24
        assert first.context["page"].paginator.num_pages == 2
        second = client.get("/?page=2")
        assert len(second.context["products"]) == 1

    def test_page_links_keep_the_filters(self, client: Client) -> None:
        for i in range(selectors.PAGE_SIZE + 1):
            _product(f"p{i:02d}", (100_000, 1))
        body = client.get("/?in_stock=on&sort=price_asc").content.decode()
        assert "?in_stock=on&amp;sort=price_asc&amp;page=2" in body

    def test_query_string_drives_the_filters(self, client: Client) -> None:
        _product("cheap", (50_000, 1))
        _product("dear", (500_000, 1))
        response = client.get("/?max_price=1000&sort=price_desc")  # ৳1,000 = 100,000 paisa
        assert [p.slug for p in response.context["products"]] == ["cheap"]

    def test_bad_input_is_shown_and_ignored(self, client: Client) -> None:
        _product("a", (50_000, 1))
        response = client.get("/?min_price=500&max_price=100&sort=bogus")
        assert response.status_code == 200
        assert "Max price must be at least the min price." in response.content.decode()
        assert [p.slug for p in response.context["products"]] == ["a"]

    def test_search_defaults_to_relevance(self, client: Client) -> None:
        _product("a", (1, 1), name="Phone")
        response = client.get("/?q=phone")
        assert response.context["filters"].sort == "relevance"

    def test_list_shows_from_price_and_sold_out(self, client: Client) -> None:
        _product("tee", (69_000, 0), (99_000, 0), name="Plain Tee")
        body = client.get("/").content.decode()
        assert "from ৳690" in body
        assert "Out of stock" in body
