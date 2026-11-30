"""Business logic (all writes) for this context.

Other apps call these functions; they never touch this app's models directly.
Stock is never written here: it changes only through apps/inventory/services.py.
"""

# Postponed annotations: `File[bytes]` is generic only for the type checker, not at runtime.
from __future__ import annotations

import textwrap
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from django.core.files.base import ContentFile, File
from django.db import transaction
from django.utils.text import slugify
from PIL import Image, ImageDraw, ImageFont, ImageOps

from apps.catalog import seed_data, tasks
from apps.catalog.models import Category, Product, ProductImage, Variant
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


# --------------------------------------------------------------------------- images (CAT-2, CAT-7)


def image_saved(*, image_id: int) -> None:
    """Call after a ProductImage is created or its file replaced: queues the thumbnail.

    Queued after commit, so the worker never looks for a row (or file) that isn't there yet.
    """
    transaction.on_commit(lambda: tasks.generate_thumbnail.delay(image_id), robust=True)


@transaction.atomic
def add_product_image(
    *, product_id: int, image: File[bytes], alt_text: str = "", position: int = 0
) -> ProductImage:
    product_image = ProductImage(product_id=product_id, alt_text=alt_text, position=position)
    product_image.image.save(Path(image.name or "image").name, image, save=False)
    product_image.save()
    image_saved(image_id=product_image.pk)
    return product_image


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
    ProductImage.objects.filter(pk=image_id).update(thumbnail=new_name)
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
