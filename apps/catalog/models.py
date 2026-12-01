"""Data and simple properties only. Business logic belongs in services.py.

Variant.stock is *available* stock. Only apps/inventory/services.py may write it (see the
PLAN.md decision log: the one agreed exception to the module-boundary rule).
"""

from typing import ClassVar

from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.search import SearchVector, SearchVectorField
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Q

# CAT-1: the tree is at most two levels deep (e.g. Electronics → Phones).
MAX_CATEGORY_DEPTH = 2
# CAT-5: "Only N left" is shown at or below this many units.
LOW_STOCK_THRESHOLD = 5


class Category(models.Model):
    """Category tree, at most 2 levels (CAT-1)."""

    name = models.CharField(max_length=100)
    slug = models.SlugField(max_length=120, unique=True)
    parent = models.ForeignKey(
        "self", on_delete=models.PROTECT, null=True, blank=True, related_name="children"
    )

    class Meta:
        verbose_name_plural = "categories"
        ordering: ClassVar = ["name"]
        constraints: ClassVar = [
            models.CheckConstraint(
                condition=~Q(parent=F("pk")), name="catalog_category_not_own_parent"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.parent.name} → {self.name}" if self.parent_id and self.parent else self.name

    def clean(self) -> None:
        """CAT-1 depth rule. Runs in ModelForms (the admin) and in catalog.services.

        A parent must be a top-level category, and a category that has children can't be moved
        under another one — either would make a third level.
        """
        if self.parent_id is None:
            return
        if self.parent_id == self.pk:
            raise ValidationError({"parent": "A category can't be its own parent."})
        if self.parent is not None and self.parent.parent_id is not None:
            raise ValidationError(
                {"parent": f"Categories can be at most {MAX_CATEGORY_DEPTH} levels deep."}
            )
        if self.pk is not None and Category.objects.filter(parent_id=self.pk).exists():
            raise ValidationError(
                {"parent": "This category has subcategories, so it must stay top-level."}
            )


class Product(models.Model):
    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=220, unique=True)
    description = models.TextField(blank=True)
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name="products")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    # CAT-6: full-text search document, computed by Postgres on every write (a stored generated
    # column), so it can never be stale, whoever writes the row (services, admin, raw SQL).
    # Name matches rank above description matches (weights A and B).
    search_vector = models.GeneratedField(
        expression=(
            SearchVector("name", weight="A", config="english")
            + SearchVector("description", weight="B", config="english")
        ),
        output_field=SearchVectorField(),
        db_persist=True,
    )

    class Meta:
        indexes: ClassVar = [
            GinIndex(fields=["search_vector"], name="catalog_product_search_gin"),
        ]

    def __str__(self) -> str:
        return self.name

    # The two properties below read `.all()`, so they use the selectors' prefetches and cost no
    # extra query in list and detail pages.
    @property
    def primary_image(self) -> "ProductImage | None":
        """CAT-2: the image with the lowest position."""
        images = list(self.images.all())
        return images[0] if images else None

    @property
    def in_stock(self) -> bool:
        return any(v.stock > 0 for v in self.variants.all())

    @property
    def first_in_stock_variant(self) -> "Variant | None":
        """The option the product page selects first: the first variant that has stock."""
        return next((v for v in self.variants.all() if v.stock > 0), None)

    @property
    def option_names(self) -> str:
        """What the options are called, for the picker's heading: "Size" or "Colour / Size"."""
        keys = sorted({key for v in self.variants.all() for key in v.attributes})
        return " / ".join(key.capitalize() for key in keys)


class ProductImage(models.Model):
    """Ordered product images; the lowest position is the primary image (CAT-2)."""

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="images")
    image = models.ImageField(upload_to="products/")
    # CAT-7: filled in by a Celery task after upload; empty until then (templates fall back to
    # the full image).
    thumbnail = models.ImageField(upload_to="products/thumbs/", blank=True)
    alt_text = models.CharField(max_length=200, blank=True)
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering: ClassVar = ["position", "pk"]

    def __str__(self) -> str:
        return f"{self.product} #{self.position}"

    @property
    def display_url(self) -> str:
        """The thumbnail if it's ready, else the original image."""
        return (self.thumbnail or self.image).url


class Variant(models.Model):
    """What is actually sold (CAT-3). Money is integer paisa."""

    class Availability(models.TextChoices):
        IN_STOCK = "in_stock", "In stock"
        LOW = "low", "Only a few left"
        OUT = "out", "Out of stock"

    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="variants")
    sku = models.CharField(max_length=64, unique=True)
    attributes = models.JSONField(default=dict, blank=True)  # e.g. {"size": "M", "colour": "red"}
    price_paisa = models.PositiveBigIntegerField()
    compare_at_price_paisa = models.PositiveBigIntegerField(null=True, blank=True)
    stock = models.PositiveIntegerField(default=0)
    # ADM-5: variants are deactivated, never deleted. An inactive variant is hidden from customers
    # and can't be added to a cart or ordered, like an inactive product. db_default keeps rows
    # inserted by code that doesn't know the column (expand step) valid.
    is_active = models.BooleanField(default=True, db_default=True)

    class Meta:
        ordering: ClassVar = ["sku"]
        constraints: ClassVar = [
            # PositiveIntegerField already adds stock >= 0 in Postgres; named here so the
            # rule (INV-1) is explicit and tested.
            models.CheckConstraint(condition=Q(stock__gte=0), name="catalog_variant_stock_gte_0"),
        ]

    def __str__(self) -> str:
        return self.sku

    def clean(self) -> None:
        """A compare-at price is the "was" price shown struck through, so it must be higher than
        the price (owner decision, Phase 10). Runs in catalog.services and the admin's forms."""
        if (
            self.compare_at_price_paisa is not None
            and self.price_paisa is not None
            and self.compare_at_price_paisa <= self.price_paisa
        ):
            raise ValidationError(
                {"compare_at_price_paisa": "The compare-at price must be higher than the price."}
            )

    @property
    def availability(self) -> "Variant.Availability":
        if self.stock <= 0:
            return self.Availability.OUT
        if self.stock <= LOW_STOCK_THRESHOLD:
            return self.Availability.LOW
        return self.Availability.IN_STOCK

    @property
    def availability_label(self) -> str:
        """CAT-5: "In stock", "Only N left" (N ≤ 5) or "Out of stock"."""
        if self.availability == self.Availability.LOW:
            return f"Only {self.stock} left"
        return str(self.availability.label)

    @property
    def is_on_sale(self) -> bool:
        return bool(self.compare_at_price_paisa and self.compare_at_price_paisa > self.price_paisa)

    @property
    def attributes_label(self) -> str:
        """e.g. "Size: M · Colour: Black"."""
        return " · ".join(f"{k.capitalize()}: {v}" for k, v in sorted(self.attributes.items()))

    @property
    def options_label(self) -> str:
        """The values only, in the same key order, for an option button: "37" or "Black · M"."""
        return " · ".join(str(v) for _, v in sorted(self.attributes.items()))

    @property
    def quantity_max(self) -> int:
        """Most a customer may add in one go: the stock, capped at 10 (CRT-3)."""
        return max(0, min(self.stock, 10))
