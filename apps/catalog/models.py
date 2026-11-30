"""Data and simple properties only. Business logic belongs in services.py.

Variant.stock is *available* stock. Only apps/inventory/services.py may write it (see the
PLAN.md decision log: the one agreed exception to the module-boundary rule).
"""

from typing import ClassVar

from django.db import models
from django.db.models import F, Q


class Category(models.Model):
    """Category tree, at most 2 levels (CAT-1; depth enforced in services, Phase 3)."""

    name = models.CharField(max_length=100)
    slug = models.SlugField(max_length=120, unique=True)
    parent = models.ForeignKey(
        "self", on_delete=models.PROTECT, null=True, blank=True, related_name="children"
    )

    class Meta:
        verbose_name_plural = "categories"
        constraints: ClassVar = [
            models.CheckConstraint(
                condition=~Q(parent=F("pk")), name="catalog_category_not_own_parent"
            ),
        ]

    def __str__(self) -> str:
        return self.name


class Product(models.Model):
    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=220, unique=True)
    description = models.TextField(blank=True)
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name="products")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return self.name


class ProductImage(models.Model):
    """Ordered product images; the lowest position is the primary image (CAT-2)."""

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="images")
    image = models.ImageField(upload_to="products/")
    alt_text = models.CharField(max_length=200, blank=True)
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering: ClassVar = ["position", "pk"]

    def __str__(self) -> str:
        return f"{self.product} #{self.position}"


class Variant(models.Model):
    """What is actually sold (CAT-3). Money is integer paisa."""

    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="variants")
    sku = models.CharField(max_length=64, unique=True)
    attributes = models.JSONField(default=dict, blank=True)  # e.g. {"size": "M", "colour": "red"}
    price_paisa = models.PositiveBigIntegerField()
    compare_at_price_paisa = models.PositiveBigIntegerField(null=True, blank=True)
    stock = models.PositiveIntegerField(default=0)

    class Meta:
        constraints: ClassVar = [
            # PositiveIntegerField already adds stock >= 0 in Postgres; named here so the
            # rule (INV-1) is explicit and tested.
            models.CheckConstraint(condition=Q(stock__gte=0), name="catalog_variant_stock_gte_0"),
        ]

    def __str__(self) -> str:
        return self.sku
