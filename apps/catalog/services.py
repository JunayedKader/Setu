"""Business logic (all writes) for this context.

Other apps call these functions; they never touch this app's models directly.
Stock is never written here: it changes only through apps/inventory/services.py.
"""

# Postponed annotations: `File[bytes]` is generic only for the type checker, not at runtime.
from __future__ import annotations

import textwrap
from collections.abc import Iterable
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any, Literal

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile, File
from django.db import models, transaction
from django.db.models import ProtectedError
from django.utils import timezone
from django.utils.text import slugify
from PIL import Image, ImageDraw, ImageFont, ImageOps

from apps.catalog import seed_data, tasks
from apps.catalog.models import Category, Product, ProductImage, Variant
from apps.inventory import selectors as inventory_selectors
from apps.inventory import services as inventory_services

DEMO_SKU = "SETU-DEMO-001"
DEMO_STOCK = 25

# CAT-7: one thumbnail size, longest side 400 px, JPEG (PLAN.md decision log).
THUMBNAIL_MAX_SIDE = 400
THUMBNAIL_QUALITY = 85


# --------------------------------------------------------------------------- categories (CAT-1)


@transaction.atomic
def create_category(*, name: str, slug: str, parent_id: int | None = None) -> Category:
    """Create a category. Raises ValidationError if it would make the tree deeper than 2."""
    category = Category(name=name, slug=slug, parent_id=parent_id)
    category.full_clean()
    category.save()
    return category


# What an update changed: field name → [old value, new value]. Empty when nothing changed.
Changes = dict[str, list[Any]]


def _apply(obj: models.Model, values: dict[str, Any]) -> Changes:
    changes: Changes = {}
    for field, new in values.items():
        old = getattr(obj, field)
        if old != new:
            changes[field] = [old, new]
            setattr(obj, field, new)
    return changes


@transaction.atomic
def update_category(
    *, category_id: int, name: str, slug: str, parent_id: int | None
) -> tuple[Category, Changes]:
    """Edit a category (ADM-5). CAT-1 is checked by Category.clean(): a parent must be
    top-level, and a category with subcategories stays top-level."""
    category = Category.objects.select_for_update().get(pk=category_id)
    changes = _apply(category, {"name": name, "slug": slug, "parent_id": parent_id})
    if changes:
        category.full_clean()
        category.save(update_fields=list(changes))
    return category, changes


class CategoryNotEmpty(Exception):
    """Only an empty category (no products, active or not, and no subcategories) is deleted."""


@transaction.atomic
def delete_category(*, category_id: int) -> str:
    """Delete an empty category (ADM-5: the only thing the staff pages ever delete).
    Returns its name. Raises CategoryNotEmpty, or Category.DoesNotExist."""
    category = Category.objects.select_for_update().get(pk=category_id)
    if category.products.exists() or category.children.exists():
        raise CategoryNotEmpty(category.name)
    name = str(category)
    try:
        category.delete()
    except ProtectedError as exc:  # a product or subcategory was added since the check
        raise CategoryNotEmpty(category.name) from exc
    return name


# --------------------------------------------------------------------------- products (ADM-5)
_PRODUCT_CLEAN_EXCLUDE = ["search_vector"]  # computed by Postgres


@transaction.atomic
def create_product(
    *, name: str, slug: str, description: str, category_id: int, is_active: bool = True
) -> Product:
    """A new product. It has no variants yet, so customers don't see it until one is added."""
    product = Product(
        name=name,
        slug=slug,
        description=description,
        category_id=category_id,
        is_active=is_active,
    )
    product.full_clean(exclude=_PRODUCT_CLEAN_EXCLUDE)
    product.save()
    return product


@transaction.atomic
def update_product(
    *, product_id: int, name: str, slug: str, description: str, category_id: int, is_active: bool
) -> tuple[Product, Changes]:
    product = Product.objects.select_for_update().defer("search_vector").get(pk=product_id)
    changes = _apply(
        product,
        {
            "name": name,
            "slug": slug,
            "description": description,
            "category_id": category_id,
            "is_active": is_active,
        },
    )
    if changes:
        product.full_clean(exclude=_PRODUCT_CLEAN_EXCLUDE)
        product.save(update_fields=[*changes, "updated_at"])
    return product, changes


@transaction.atomic
def set_product_active(*, product_id: int, active: bool) -> bool:
    """Deactivate or reactivate a product (ADM-5). False if it already was.
    Customers' carts drop an inactive product's lines on their next view ("no longer
    available"), and it can't be ordered."""
    updated = (
        Product.objects.filter(pk=product_id)
        .exclude(is_active=active)
        .update(is_active=active, updated_at=timezone.now())
    )
    if not updated and not Product.objects.filter(pk=product_id).exists():
        raise Product.DoesNotExist(f"Product {product_id} does not exist")
    return updated == 1


class ProductInUse(Exception):
    """The product can't be deleted: one of its variants was ordered or reserved by an order.
    Order history keeps pointing at it, so it can only be deactivated."""


@dataclass(frozen=True)
class DeletedProduct:
    """What a product delete removed, for the staff action log."""

    name: str
    slug: str
    skus: list[str]
    files: list[str]  # photo originals and thumbnails, removed from storage after commit
    stock_adjustments: list[dict[str, object]]  # copies of the removed INV-4 rows


@dataclass(frozen=True)
class DeletePreview:
    variant_count: int
    photo_count: int
    stock_adjustment_count: int


def delete_preview(*, product_id: int) -> DeletePreview:
    """What deleting this product would remove (shown on the confirmation page)."""
    variant_ids = list(Variant.objects.filter(product_id=product_id).values_list("pk", flat=True))
    return DeletePreview(
        variant_count=len(variant_ids),
        photo_count=ProductImage.objects.filter(product_id=product_id).count(),
        stock_adjustment_count=inventory_selectors.adjustment_count(variant_ids),
    )


@transaction.atomic
def delete_product(*, product_id: int) -> DeletedProduct:
    """Delete a product that was never ordered (ADM-5, Admin only: the caller checks the role).

    Removes its variants, photos (files after commit, catalog.receivers), cart lines and stock
    adjustments. Raises ProductInUse, with nothing changed, if any variant is referenced by an
    order line or a stock reservation (both PROTECT), or Product.DoesNotExist.

    The variant rows are locked first. A checkout that reaches them later waits, then finds
    them gone and fails as "unavailable"; one that got there first commits its order, and this
    delete then sees the order line and refuses.
    """
    product = Product.objects.select_for_update().defer("search_vector").get(pk=product_id)
    variants = list(
        Variant.objects.select_for_update().filter(product_id=product_id).order_by("pk")
    )
    files = [
        name
        for pair in ProductImage.objects.filter(product_id=product_id).values_list(
            "image", "thumbnail"
        )
        for name in pair
        if name
    ]
    removed = inventory_services.delete_adjustments(variant_ids=[v.pk for v in variants])
    try:
        Variant.objects.filter(pk__in=[v.pk for v in variants]).delete()
        product.delete()  # photos cascade; their files go after commit
    except ProtectedError as exc:
        raise ProductInUse(product.name) from exc  # the rollback restores the adjustments
    return DeletedProduct(
        name=product.name,
        slug=product.slug,
        skus=[v.sku for v in variants],
        files=files,
        stock_adjustments=removed,
    )


# ----------------------------------------------------------------------- variants (CAT-3, ADM-5)
# Variant.stock is never written here: every save names its fields, and stock changes only
# through inventory.services.adjust_stock (INV-4).
_VARIANT_FIELDS = ("sku", "attributes", "price_paisa", "compare_at_price_paisa")


@transaction.atomic
def create_variant(
    *,
    product_id: int,
    sku: str,
    attributes: dict[str, str],
    price_paisa: int,
    compare_at_price_paisa: int | None = None,
) -> Variant:
    """A new variant with no stock: staff add units with a logged stock adjustment."""
    variant = Variant(
        product_id=product_id,
        sku=sku,
        attributes=attributes,
        price_paisa=price_paisa,
        compare_at_price_paisa=compare_at_price_paisa,
    )
    variant.full_clean()
    variant.save()
    return variant


@transaction.atomic
def update_variant(
    *,
    variant_id: int,
    sku: str,
    attributes: dict[str, str],
    price_paisa: int,
    compare_at_price_paisa: int | None,
) -> tuple[Variant, Changes]:
    """Edit SKU, attributes and prices. Orders keep their own copy of SKU and price, and carts
    warn about a price change (CRT-4), so editing is safe."""
    variant = Variant.objects.select_for_update().get(pk=variant_id)
    changes = _apply(
        variant,
        {
            "sku": sku,
            "attributes": attributes,
            "price_paisa": price_paisa,
            "compare_at_price_paisa": compare_at_price_paisa,
        },
    )
    if changes:
        variant.full_clean()
        variant.save(update_fields=[f for f in _VARIANT_FIELDS if f in changes])
    return variant, changes


@transaction.atomic
def set_variant_active(*, variant_id: int, active: bool) -> bool:
    """Deactivate or reactivate a variant (ADM-5). False if it already was."""
    updated = (
        Variant.objects.filter(pk=variant_id).exclude(is_active=active).update(is_active=active)
    )
    if not updated and not Variant.objects.filter(pk=variant_id).exists():
        raise Variant.DoesNotExist(f"Variant {variant_id} does not exist")
    return updated == 1


# --------------------------------------------------------------------------- images (CAT-2, CAT-7)
# ADM-5: JPEG, PNG or WebP, at most 5 MB. The real format comes from the file's content (Pillow),
# never from its name, and the stored name gets the matching extension.
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000  # e.g. 8000 x 5000; larger ones are refused before decoding
IMAGE_FORMATS = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}


def validate_image(image: File[bytes]) -> str:
    """Raise ValidationError unless `image` is a JPEG, PNG or WebP of at most 5 MB.
    Returns the file extension for its real format. Leaves the file at position 0."""
    if image.size is None or image.size > MAX_IMAGE_BYTES:
        raise ValidationError("The photo is larger than 5 MB.", code="too_big")
    try:
        image.seek(0)
        with Image.open(image) as im:
            image_format, (width, height) = im.format, im.size
            if width * height > MAX_IMAGE_PIXELS:
                raise ValidationError("The photo has too many pixels.", code="too_many_pixels")
            im.verify()  # reads the whole file: catches truncated and corrupt images
    except ValidationError:
        raise
    except Exception as exc:  # UnidentifiedImageError, DecompressionBombError, OSError …
        raise ValidationError("This file isn't a photo we can read.", code="unreadable") from exc
    finally:
        image.seek(0)
    if image_format not in IMAGE_FORMATS:
        raise ValidationError("Upload a JPEG, PNG or WebP photo.", code="format")
    return IMAGE_FORMATS[image_format]


def _storage_name(image: File[bytes], extension: str) -> str:
    stem = slugify(Path(image.name or "photo").stem)[:60] or "photo"
    return f"{stem}{extension}"


def image_saved(*, image_id: int) -> None:
    """Call after a ProductImage is created or its file replaced: queues the thumbnail.

    Queued after commit, so the worker never looks for a row (or file) that isn't there yet.
    """
    transaction.on_commit(lambda: tasks.generate_thumbnail.delay(image_id), robust=True)


def remove_files_after_commit(names: Iterable[str | None]) -> None:
    """Delete these stored files (a replaced or deleted photo's original and thumbnail) in a
    Celery task, after the transaction commits: a rollback keeps the photo and its files."""
    to_delete = sorted({n for n in names if n})
    if to_delete:
        transaction.on_commit(lambda: tasks.delete_files.delay(to_delete), robust=True)


def _lock_product(product_id: int) -> None:
    """Photo positions are renumbered under the product's row lock, so two staff members
    uploading or reordering at once can't hand out the same position."""
    Product.objects.select_for_update().only("pk").get(pk=product_id)


def _renumber(images: list[ProductImage]) -> None:
    changed = []
    for position, image in enumerate(images):
        if image.position != position:
            image.position = position
            changed.append(image)
    ProductImage.objects.bulk_update(changed, ["position"])


@transaction.atomic
def add_product_image(
    *, product_id: int, image: File[bytes], alt_text: str = "", position: int | None = None
) -> ProductImage:
    """Upload a photo. Without a position it goes last. Raises ValidationError for a file
    that isn't a JPEG, PNG or WebP of at most 5 MB."""
    extension = validate_image(image)
    _lock_product(product_id)
    if position is None:
        last = (
            ProductImage.objects.filter(product_id=product_id)
            .order_by("-position")
            .values_list("position", flat=True)
            .first()
        )
        position = 0 if last is None else last + 1
    product_image = ProductImage(product_id=product_id, alt_text=alt_text, position=position)
    product_image.image.save(_storage_name(image, extension), image, save=False)
    product_image.save()
    image_saved(image_id=product_image.pk)
    return product_image


@transaction.atomic
def replace_image(*, image_id: int, image: File[bytes]) -> str:
    """Swap a photo's file, keeping its alt text and position. The old original and thumbnail
    are deleted after commit; customers see the new original until its thumbnail is made.
    Returns the old file name."""
    extension = validate_image(image)
    product_image = ProductImage.objects.select_for_update().get(pk=image_id)
    old_names = [product_image.image.name, product_image.thumbnail.name]
    product_image.image.save(_storage_name(image, extension), image, save=False)
    product_image.thumbnail = ""
    product_image.save(update_fields=["image", "thumbnail"])
    image_saved(image_id=product_image.pk)
    remove_files_after_commit(old_names)
    return old_names[0] or ""


@transaction.atomic
def update_image_alt_text(*, image_id: int, alt_text: str) -> Changes:
    product_image = ProductImage.objects.select_for_update().get(pk=image_id)
    changes = _apply(product_image, {"alt_text": alt_text})
    if changes:
        product_image.full_clean(exclude=["image", "thumbnail"])
        product_image.save(update_fields=["alt_text"])
    return changes


@transaction.atomic
def delete_image(*, image_id: int) -> int:
    """Delete a photo; the others close the gap (the new first one becomes primary). Its files
    are removed after commit (catalog.receivers). Returns the product ID."""
    product_id = ProductImage.objects.values_list("product_id", flat=True).get(pk=image_id)
    _lock_product(product_id)
    ProductImage.objects.get(pk=image_id).delete()
    _renumber(list(ProductImage.objects.filter(product_id=product_id).order_by("position", "pk")))
    return product_id


@transaction.atomic
def move_image(*, image_id: int, direction: Literal["up", "down"]) -> bool:
    """Move a photo one place earlier ("up") or later. The lowest position is the primary
    photo (CAT-2). False if it's already first (or last)."""
    product_id = ProductImage.objects.values_list("product_id", flat=True).get(pk=image_id)
    _lock_product(product_id)
    images = list(ProductImage.objects.filter(product_id=product_id).order_by("position", "pk"))
    index = next(i for i, im in enumerate(images) if im.pk == image_id)
    target = index - 1 if direction == "up" else index + 1
    if not 0 <= target < len(images):
        return False
    images[index], images[target] = images[target], images[index]
    _renumber(images)
    return True


def _to_rgb(im: Image.Image) -> Image.Image:
    """JPEG has no transparency: put transparent images on white instead of black."""
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        background = Image.new("RGB", rgba.size, "white")
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    return im.convert("RGB")


def make_thumbnail_bytes(source: File[bytes]) -> bytes:
    """A JPEG no larger than 400x400 that keeps the aspect ratio and the photo's orientation."""
    with Image.open(source) as opened:
        im = ImageOps.exif_transpose(opened)  # phone photos store rotation in EXIF
        im.thumbnail((THUMBNAIL_MAX_SIDE, THUMBNAIL_MAX_SIDE))
        buffer = BytesIO()
        _to_rgb(im).save(buffer, "JPEG", quality=THUMBNAIL_QUALITY, optimize=True)
    return buffer.getvalue()


def generate_thumbnail(*, image_id: int) -> bool:
    """CAT-7: (re)build the thumbnail for one image. Runs in a Celery task, never a request.

    Returns False if the image row or file is gone (deleted before the task ran). Safe to run
    twice: the old thumbnail file is replaced, and only the thumbnail column is written, so a
    concurrent edit of the alt text or position isn't overwritten.
    """
    product_image = ProductImage.objects.filter(pk=image_id).first()
    image_name = product_image.image.name if product_image is not None else None
    if product_image is None or not image_name:
        return False
    storage = product_image.image.storage
    if not storage.exists(image_name):
        return False
    with product_image.image.open("rb") as source:
        data = make_thumbnail_bytes(source)

    old_name = product_image.thumbnail.name
    stem = Path(image_name).stem
    new_name = storage.save(f"products/thumbs/{stem}_{THUMBNAIL_MAX_SIDE}.jpg", ContentFile(data))
    # Only if the photo still has the file this thumbnail was made from: if staff replaced it
    # meanwhile, a newer task builds the right one, and this thumbnail is thrown away.
    updated = ProductImage.objects.filter(pk=image_id, image=image_name).update(thumbnail=new_name)
    if not updated:
        storage.delete(new_name)
        return False
    if old_name and old_name != new_name:
        storage.delete(old_name)
    return True


# --------------------------------------------------------------------------- seed data


def placeholder_image(*, text: str, colour: str, number: int) -> ContentFile[bytes]:
    """A generated 800x800 JPEG: a coloured tile with the product name (no licensing, offline)."""
    im = Image.new("RGB", (800, 800), colour)
    draw = ImageDraw.Draw(im)
    font = ImageFont.load_default(size=44)
    small = ImageFont.load_default(size=28)
    lines = textwrap.wrap(text, width=18)[:4]
    y = 400 - 30 * len(lines)
    for line in lines:
        draw.text((400, y), line, fill="white", font=font, anchor="mm")
        y += 60
    draw.text((400, 740), f"Setu · photo {number}", fill="#e6e6e6", font=small, anchor="mm")
    buffer = BytesIO()
    im.save(buffer, "JPEG", quality=85)
    return ContentFile(buffer.getvalue())


@transaction.atomic
def seed_catalog() -> int:
    """Load the demo catalog in seed_data.py. Returns how many products were created.

    Idempotent: categories and products are matched by slug, and an existing product is left
    alone (its variants, stock and images aren't touched again). Stock goes through inventory,
    so every seeded unit has a logged adjustment (INV-4).
    """
    created_products = 0
    for seed_category in seed_data.CATEGORIES:
        parent = (
            Category.objects.get(slug=seed_category.parent_slug)
            if seed_category.parent_slug
            else None
        )
        category = Category.objects.filter(slug=seed_category.slug).first()
        if category is None:
            category = create_category(
                name=seed_category.name,
                slug=seed_category.slug,
                parent_id=parent.pk if parent else None,
            )
        for seed_product in seed_category.products:
            product, created = Product.objects.get_or_create(
                slug=slugify(seed_product.name),
                defaults={
                    "name": seed_product.name,
                    "description": seed_product.description,
                    "category": category,
                },
            )
            if not created:
                continue
            created_products += 1
            for number, seed_variant in enumerate(seed_product.variants, start=1):
                variant = Variant.objects.create(
                    product=product,
                    sku=f"SEED-{product.pk:04d}-{number}",
                    attributes=seed_variant.attributes,
                    price_paisa=seed_variant.price_taka * 100,
                    compare_at_price_paisa=(
                        seed_variant.compare_at_taka * 100 if seed_variant.compare_at_taka else None
                    ),
                )
                if seed_variant.stock:
                    inventory_services.adjust_stock(
                        variant_id=variant.pk,
                        delta=seed_variant.stock,
                        reason="seed",
                        actor="system:seed",
                    )
            for number in range(1, seed_product.image_count + 1):
                image = placeholder_image(
                    text=seed_product.name, colour=seed_product.colour, number=number
                )
                image.name = f"{product.slug}-{number}.jpg"
                add_product_image(
                    product_id=product.pk,
                    image=image,
                    alt_text=f"{seed_product.name}, photo {number}",
                    position=number - 1,
                )
    return created_products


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
