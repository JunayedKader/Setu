"""Read queries for this context.

Other apps read through these functions; they never touch this app's models directly.

The customer-facing queries run a fixed number of SQL statements however many products,
variants or images there are (prefetches, no lazy loads in templates) — checked in the tests.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from django.contrib.postgres.search import SearchQuery, SearchRank
from django.db.models import Count, Exists, F, Min, OuterRef, Prefetch, Q, QuerySet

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
    is_available: bool  # product and variant are both active (ADM-5)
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
    """Everything the list and detail templates read, loaded up front. Only active variants:
    an inactive one is hidden from customers (ADM-5), so `product.variants.all` and
    `Product.in_stock` never see it."""
    return (
        products.select_related("category", "category__parent")
        .prefetch_related(
            Prefetch("variants", queryset=Variant.objects.filter(is_active=True).order_by("sku")),
            Prefetch("images", queryset=ProductImage.objects.order_by("position", "pk")),
        )
        .defer("search_vector")  # never displayed; can be large
    )


def _for_sale() -> QuerySet[Product]:
    """Active products with at least one active variant. A product whose variants are all
    inactive (or that has none) can't be bought, so customers don't see it (owner decision,
    Phase 10): it's missing from the list and its page is a 404, like an inactive product."""
    has_active_variant = Variant.objects.filter(product=OuterRef("pk"), is_active=True)
    return Product.objects.filter(Exists(has_active_variant), is_active=True)


def active_products() -> QuerySet[Product]:
    """Products customers may see, newest first, with variants and images prefetched."""
    return _with_display_data(_for_sale()).order_by("-created_at", "pk")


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
    products = _for_sale().annotate(
        min_price_paisa=Min("variants__price_paisa", filter=Q(variants__is_active=True))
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
        matching = Variant.objects.filter(variant_q, product=OuterRef("pk"), is_active=True)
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
            is_available=v.product.is_active and v.is_active,
            variant_label=v.attributes_label,
        )
        for v in variants
    }


# --------------------------------------------------------------------------- staff (ADM-5)
# The staff pages see everything, active or not. Customers never reach these queries.

StaffStatus = Literal["", "active", "inactive"]


@dataclass(frozen=True)
class StaffProductFilters:
    query: str = ""  # name, slug or a variant's SKU (contains, any case)
    category_id: int | None = None  # a top-level category includes its subcategories
    status: StaffStatus = ""


def staff_products(filters: StaffProductFilters) -> QuerySet[Product]:
    """The staff product list, newest first, with counts for the table. A fixed number of
    queries per page: the counts are annotations and only the images are prefetched."""
    products = Product.objects.all()
    query = filters.query.strip()
    if query:
        sku_match = Variant.objects.filter(product=OuterRef("pk"), sku__icontains=query)
        products = products.filter(
            Q(name__icontains=query) | Q(slug__icontains=query) | Exists(sku_match)
        )
    if filters.category_id is not None:
        products = products.filter(
            Q(category_id=filters.category_id) | Q(category__parent_id=filters.category_id)
        )
    if filters.status == "active":
        products = products.filter(is_active=True)
    elif filters.status == "inactive":
        products = products.filter(is_active=False)
    return (
        products.select_related("category", "category__parent")
        .annotate(
            variant_count=Count("variants", distinct=True),
            active_variant_count=Count(
                "variants", filter=Q(variants__is_active=True), distinct=True
            ),
        )
        .prefetch_related(
            Prefetch("images", queryset=ProductImage.objects.order_by("position", "pk"))
        )
        .defer("search_vector")
        .order_by("-created_at", "-pk")
    )


def staff_product(product_id: int) -> Product | None:
    """One product with ALL its variants (active or not) and its photos."""
    return (
        Product.objects.select_related("category", "category__parent")
        .prefetch_related(
            Prefetch("variants", queryset=Variant.objects.order_by("sku")),
            Prefetch("images", queryset=ProductImage.objects.order_by("position", "pk")),
        )
        .defer("search_vector")
        .filter(pk=product_id)
        .first()
    )


def staff_variant(variant_id: int) -> Variant | None:
    return (
        Variant.objects.select_related("product")
        .defer("product__search_vector")
        .filter(pk=variant_id)
        .first()
    )


def staff_image(image_id: int) -> ProductImage | None:
    return (
        ProductImage.objects.select_related("product")
        .defer("product__search_vector")
        .filter(pk=image_id)
        .first()
    )


def product_images(product_id: int) -> list[ProductImage]:
    return list(ProductImage.objects.filter(product_id=product_id).order_by("position", "pk"))


def staff_categories() -> list[Category]:
    """Every category as a tree in reading order (each parent, then its children), with the
    number of products and subcategories (a category can be deleted only when both are 0)."""
    rows = list(
        Category.objects.select_related("parent").annotate(
            product_count=Count("products", distinct=True),
            child_count=Count("children", distinct=True),
        )
    )
    children: dict[int, list[Category]] = {}
    for row in rows:
        if row.parent_id is not None:
            children.setdefault(row.parent_id, []).append(row)
    ordered: list[Category] = []
    for row in sorted((r for r in rows if r.parent_id is None), key=lambda r: r.name.lower()):
        ordered.append(row)
        ordered.extend(sorted(children.get(row.pk, []), key=lambda r: r.name.lower()))
    return ordered


def staff_category(category_id: int) -> Category | None:
    return (
        Category.objects.select_related("parent")
        .annotate(
            product_count=Count("products", distinct=True),
            child_count=Count("children", distinct=True),
        )
        .filter(pk=category_id)
        .first()
    )


def category_choices() -> list[tuple[int, str]]:
    """Every category for a product's category menu, as "Parent → Child", in tree order."""
    return [(c.pk, str(c)) for c in staff_categories()]


def parent_choices(*, exclude_id: int | None = None) -> list[tuple[int, str]]:
    """Top-level categories that can be a parent (CAT-1), never the category itself."""
    parents = Category.objects.filter(parent__isnull=True).order_by("name")
    if exclude_id is not None:
        parents = parents.exclude(pk=exclude_id)
    return [(c.pk, c.name) for c in parents]
