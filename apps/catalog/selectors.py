"""Read queries for this context.

Other apps read through these functions; they never touch this app's models directly.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from django.db.models import Prefetch, QuerySet

from apps.catalog.models import Product, Variant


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


def active_products() -> QuerySet[Product]:
    """Products customers may see, with their variants (in SKU order) prefetched."""
    return (
        Product.objects.filter(is_active=True)
        .select_related("category")
        .prefetch_related(Prefetch("variants", queryset=Variant.objects.order_by("sku")))
        .order_by("-created_at", "pk")
    )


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
        )
        for v in variants
    }
