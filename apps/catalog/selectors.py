"""Read queries for this context.

Other apps read through these functions; they never touch this app's models directly.

The customer-facing queries run a fixed number of SQL statements however many products,
variants or images there are (prefetches, no lazy loads in templates) — checked in the tests.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from django.contrib.postgres.search import SearchQuery, SearchRank
from django.db.models import Exists, F, Min, OuterRef, Prefetch, Q, QuerySet

from apps.catalog.models import Category, Product, ProductImage, Variant

PAGE_SIZE = 24  # CAT-4

Sort = Literal["newest", "price_asc", "price_desc", "relevance"]
SORTS: dict[Sort, str] = {
    "newest": "Newest",
    "price_asc": "Price: low to high",
    "price_desc": "Price: high to low",
    "relevance": "Best match",
}


@dataclass(frozen=True)
class VariantSnapshot:
    """What other apps (cart, orders) may know about a variant."""

    id: int
    sku: str
    product_name: str
    product_slug: str
    price_paisa: int
    stock: int
    is_available: bool  # product is active
    variant_label: str = ""  # "Size: M · Colour: Black"; "" for a product with one plain variant


@dataclass(frozen=True)
class ProductFilters:
    """CAT-4 / CAT-6 options for the product list. Prices are in paisa."""

    category_slug: str | None = None
    min_price_paisa: int | None = None
    max_price_paisa: int | None = None
    in_stock: bool = False
    query: str = ""
    sort: Sort = "newest"


def _with_display_data(products: QuerySet[Product]) -> QuerySet[Product]:
    """Everything the list and detail templates read, loaded up front."""
    return (
        products.select_related("category", "category__parent")
        .prefetch_related(
            Prefetch("variants", queryset=Variant.objects.order_by("sku")),
            Prefetch("images", queryset=ProductImage.objects.order_by("position", "pk")),
        )
        .defer("search_vector")  # never displayed; can be large
    )


def active_products() -> QuerySet[Product]:
    """Products customers may see, newest first, with variants and images prefetched."""
    return _with_display_data(Product.objects.filter(is_active=True)).order_by("-created_at", "pk")


def product_for_customer(slug: str) -> Product | None:
    """An active product by slug, or None (inactive products are 404 to customers)."""
    return active_products().filter(slug=slug).first()


def product_list(filters: ProductFilters) -> QuerySet[Product]:
    """CAT-4 filters and sorts, CAT-6 search.

    - Category: a top-level category includes the products of its subcategories.
    - Price range and in-stock: a product matches if ONE of its variants satisfies all the
      variant conditions together (in the price range, and in stock if asked).
    - Price sorts use the product's lowest variant price.
    - Search: Postgres full-text on name (weighted higher) and description, ranked when the
      sort is "relevance" (the default whenever there is a query).
    """
    products = Product.objects.filter(is_active=True).annotate(
        min_price_paisa=Min("variants__price_paisa")
    )

    if filters.category_slug:
        products = products.filter(
            Q(category__slug=filters.category_slug)
            | Q(category__parent__slug=filters.category_slug)
        )

    variant_q = Q()
    if filters.min_price_paisa is not None:
        variant_q &= Q(price_paisa__gte=filters.min_price_paisa)
    if filters.max_price_paisa is not None:
        variant_q &= Q(price_paisa__lte=filters.max_price_paisa)
    if filters.in_stock:
        variant_q &= Q(stock__gt=0)
    if variant_q:
        matching = Variant.objects.filter(variant_q, product=OuterRef("pk"))
        products = products.filter(Exists(matching))

    query = filters.query.strip()
    sort = filters.sort
    if query:
        search = SearchQuery(query, config="english", search_type="websearch")
        products = products.filter(search_vector=search).annotate(
            rank=SearchRank(F("search_vector"), search)
        )
    elif sort == "relevance":
        sort = "newest"  # nothing to rank by

    order: dict[Sort, tuple[str, ...]] = {
        "newest": ("-created_at", "-pk"),
        "price_asc": ("min_price_paisa", "-created_at", "-pk"),
        "price_desc": ("-min_price_paisa", "-created_at", "-pk"),
        "relevance": ("-rank", "-created_at", "-pk"),
    }
    return _with_display_data(products).order_by(*order[sort])


def category_tree() -> list[Category]:
    """Top-level categories with their subcategories prefetched (for navigation and filters)."""
    return list(
        Category.objects.filter(parent__isnull=True).prefetch_related(
            Prefetch("children", queryset=Category.objects.order_by("name"))
        )
    )


def category_by_slug(slug: str) -> Category | None:
    return Category.objects.select_related("parent").filter(slug=slug).first()


@dataclass(frozen=True)
class ProductRef:
    id: int
    name: str


def products_for_variants(variant_ids: Iterable[int]) -> dict[int, ProductRef]:
    """Variant ID → its product (ID and current name), active or not. For the sales report."""
    rows = Variant.objects.filter(pk__in=list(variant_ids)).values_list(
        "pk", "product_id", "product__name"
    )
    return {pk: ProductRef(id=product_id, name=name) for pk, product_id, name in rows}


def variant_snapshots(variant_ids: Iterable[int]) -> dict[int, VariantSnapshot]:
    """Snapshots keyed by variant ID. Unknown IDs are simply missing from the result."""
    variants = Variant.objects.filter(pk__in=list(variant_ids)).select_related("product")
    return {
        v.pk: VariantSnapshot(
            id=v.pk,
            sku=v.sku,
            product_name=v.product.name,
            product_slug=v.product.slug,
            price_paisa=v.price_paisa,
            stock=v.stock,
            is_available=v.product.is_active,
            variant_label=v.attributes_label,
        )
        for v in variants
    }
