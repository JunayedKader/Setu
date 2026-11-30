"""Business logic (all writes) for this context.

Other apps call these functions; they never touch this app's models directly.
"""

from dataclasses import dataclass

from django.db import transaction

from apps.catalog.models import Category, Product, Variant
from apps.inventory import services as inventory_services

DEMO_SKU = "SETU-DEMO-001"
DEMO_STOCK = 25


@dataclass(frozen=True)
class SeedResult:
    variant_id: int
    created: bool


@transaction.atomic
def seed_demo_catalog() -> SeedResult:
    """One category, one product, one variant with stock. Safe to run repeatedly."""
    category, _ = Category.objects.get_or_create(
        slug="electronics", defaults={"name": "Electronics"}
    )
    product, _ = Product.objects.get_or_create(
        slug="setu-demo-phone",
        defaults={
            "name": "Setu Demo Phone",
            "description": "A demo product for the walking skeleton.",
            "category": category,
        },
    )
    variant, created = Variant.objects.get_or_create(
        sku=DEMO_SKU,
        defaults={
            "product": product,
            "attributes": {"colour": "black"},
            "price_paisa": 125_000,  # ৳1,250
        },
    )
    if created:
        # Stock only ever changes through inventory, which also logs the adjustment (INV-4).
        inventory_services.adjust_stock(
            variant_id=variant.pk, delta=DEMO_STOCK, reason="seed", actor="system:seed"
        )
    return SeedResult(variant_id=variant.pk, created=created)
