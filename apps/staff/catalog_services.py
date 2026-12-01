"""Staff catalog management (ADM-5): each write calls the catalog or inventory service that owns
the rule and, in the same transaction, logs a StaffAction (ADM-4). If the service refuses
(ValidationError, CategoryNotEmpty, InsufficientStock), nothing is changed and nothing is logged.

No business rules here, like the rest of this app.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from django.db import transaction

from apps.catalog import services as catalog_services
from apps.inventory import services as inventory_services
from apps.staff.services import Who, log_action

if TYPE_CHECKING:
    from django.core.files.base import File

CATEGORY = "catalog.category"
PRODUCT = "catalog.product"
VARIANT = "catalog.variant"
IMAGE = "catalog.productimage"


# ---------------------------------------------------------------------------- categories
def create_category(*, who: Who, name: str, slug: str, parent_id: int | None) -> Any:
    with transaction.atomic():
        category = catalog_services.create_category(name=name, slug=slug, parent_id=parent_id)
        log_action(
            who=who,
            action="catalog.category.create",
            object_type=CATEGORY,
            object_id=category.pk,
            object_repr=str(category),
            detail={"slug": slug, "parent_id": parent_id},
        )
    return category


def update_category(
    *, who: Who, category_id: int, name: str, slug: str, parent_id: int | None
) -> bool:
    """False if nothing changed (nothing is logged then)."""
    with transaction.atomic():
        category, changes = catalog_services.update_category(
            category_id=category_id, name=name, slug=slug, parent_id=parent_id
        )
        if changes:
            log_action(
                who=who,
                action="catalog.category.update",
                object_type=CATEGORY,
                object_id=category.pk,
                object_repr=str(category),
                detail={"changes": changes},
            )
    return bool(changes)


def delete_category(*, who: Who, category_id: int) -> str:
    with transaction.atomic():
        name = catalog_services.delete_category(category_id=category_id)
        log_action(
            who=who,
            action="catalog.category.delete",
            object_type=CATEGORY,
            object_id=category_id,
            object_repr=name,
        )
    return name


# ---------------------------------------------------------------------------- products
def create_product(
    *, who: Who, name: str, slug: str, description: str, category_id: int, is_active: bool
) -> Any:
    with transaction.atomic():
        product = catalog_services.create_product(
            name=name,
            slug=slug,
            description=description,
            category_id=category_id,
            is_active=is_active,
        )
        log_action(
            who=who,
            action="catalog.product.create",
            object_type=PRODUCT,
            object_id=product.pk,
            object_repr=product.name,
            detail={"slug": slug, "category_id": category_id, "is_active": is_active},
        )
    return product


def update_product(
    *,
    who: Who,
    product_id: int,
    name: str,
    slug: str,
    description: str,
    category_id: int,
    is_active: bool,
) -> bool:
    with transaction.atomic():
        product, changes = catalog_services.update_product(
            product_id=product_id,
            name=name,
            slug=slug,
            description=description,
            category_id=category_id,
            is_active=is_active,
        )
        if changes:
            if "description" in changes:  # can be long: the log only says that it changed
                changes["description"] = ["(old text)", "(new text)"]
            log_action(
                who=who,
                action="catalog.product.update",
                object_type=PRODUCT,
                object_id=product.pk,
                object_repr=product.name,
                detail={"changes": changes},
            )
    return bool(changes)


def set_product_active(*, who: Who, product_id: int, name: str, active: bool) -> bool:
    with transaction.atomic():
        changed = catalog_services.set_product_active(product_id=product_id, active=active)
        if changed:
            log_action(
                who=who,
                action=f"catalog.product.{'activate' if active else 'deactivate'}",
                object_type=PRODUCT,
                object_id=product_id,
                object_repr=name,
            )
    return changed


def delete_product(*, who: Who, product_id: int) -> str:
    """Admin only (the view checks the role). The log entry keeps what the delete removed,
    including a copy of the stock-adjustment history (INV-4). Raises ProductInUse with
    nothing changed if the product was ever ordered. Returns the product's name."""
    with transaction.atomic():
        deleted = catalog_services.delete_product(product_id=product_id)
        log_action(
            who=who,
            action="catalog.product.delete",
            object_type=PRODUCT,
            object_id=product_id,
            object_repr=deleted.name,
            detail={
                "slug": deleted.slug,
                "skus": deleted.skus,
                "files": deleted.files,
                "stock_adjustments": deleted.stock_adjustments,
            },
        )
    return deleted.name


# ---------------------------------------------------------------------------- variants
def create_variant(
    *,
    who: Who,
    product_id: int,
    sku: str,
    attributes: dict[str, str],
    price_paisa: int,
    compare_at_price_paisa: int | None,
) -> Any:
    with transaction.atomic():
        variant = catalog_services.create_variant(
            product_id=product_id,
            sku=sku,
            attributes=attributes,
            price_paisa=price_paisa,
            compare_at_price_paisa=compare_at_price_paisa,
        )
        log_action(
            who=who,
            action="catalog.variant.create",
            object_type=VARIANT,
            object_id=variant.pk,
            object_repr=variant.sku,
            detail={
                "product_id": product_id,
                "attributes": attributes,
                "price_paisa": price_paisa,
                "compare_at_price_paisa": compare_at_price_paisa,
            },
        )
    return variant


def update_variant(
    *,
    who: Who,
    variant_id: int,
    sku: str,
    attributes: dict[str, str],
    price_paisa: int,
    compare_at_price_paisa: int | None,
) -> bool:
    with transaction.atomic():
        variant, changes = catalog_services.update_variant(
            variant_id=variant_id,
            sku=sku,
            attributes=attributes,
            price_paisa=price_paisa,
            compare_at_price_paisa=compare_at_price_paisa,
        )
        if changes:
            log_action(
                who=who,
                action="catalog.variant.update",
                object_type=VARIANT,
                object_id=variant.pk,
                object_repr=variant.sku,
                detail={"changes": changes},
            )
    return bool(changes)


def set_variant_active(*, who: Who, variant_id: int, sku: str, active: bool) -> bool:
    with transaction.atomic():
        changed = catalog_services.set_variant_active(variant_id=variant_id, active=active)
        if changed:
            log_action(
                who=who,
                action=f"catalog.variant.{'activate' if active else 'deactivate'}",
                object_type=VARIANT,
                object_id=variant_id,
                object_repr=sku,
            )
    return changed


def adjust_stock(*, who: Who, variant_id: int, sku: str, delta: int, reason: str) -> None:
    """INV-4: the stock adjustment row (who, when, how much, why) and the staff log entry."""
    with transaction.atomic():
        inventory_services.adjust_stock(
            variant_id=variant_id, delta=delta, reason=reason, actor=who.email
        )
        log_action(
            who=who,
            action="inventory.adjust",
            object_type=VARIANT,
            object_id=variant_id,
            object_repr=sku,
            detail={"delta": delta, "reason": reason},
        )


# ---------------------------------------------------------------------------- photos
def upload_image(
    *, who: Who, product_id: int, product_name: str, image: File[bytes], alt_text: str
) -> Any:
    with transaction.atomic():
        product_image = catalog_services.add_product_image(
            product_id=product_id, image=image, alt_text=alt_text
        )
        log_action(
            who=who,
            action="catalog.image.upload",
            object_type=IMAGE,
            object_id=product_image.pk,
            object_repr=product_name,
            detail={"product_id": product_id, "file": product_image.image.name},
        )
    return product_image


def replace_image(*, who: Who, image_id: int, product_name: str, image: File[bytes]) -> None:
    with transaction.atomic():
        old_name = catalog_services.replace_image(image_id=image_id, image=image)
        log_action(
            who=who,
            action="catalog.image.replace",
            object_type=IMAGE,
            object_id=image_id,
            object_repr=product_name,
            detail={"old_file": old_name},
        )


def update_image_alt_text(*, who: Who, image_id: int, product_name: str, alt_text: str) -> bool:
    with transaction.atomic():
        changes = catalog_services.update_image_alt_text(image_id=image_id, alt_text=alt_text)
        if changes:
            log_action(
                who=who,
                action="catalog.image.update",
                object_type=IMAGE,
                object_id=image_id,
                object_repr=product_name,
                detail={"changes": changes},
            )
    return bool(changes)


def delete_image(*, who: Who, image_id: int, product_name: str) -> int:
    with transaction.atomic():
        product_id = catalog_services.delete_image(image_id=image_id)
        log_action(
            who=who,
            action="catalog.image.delete",
            object_type=IMAGE,
            object_id=image_id,
            object_repr=product_name,
            detail={"product_id": product_id},
        )
    return product_id


def move_image(
    *, who: Who, image_id: int, product_name: str, direction: Literal["up", "down"]
) -> bool:
    with transaction.atomic():
        moved = catalog_services.move_image(image_id=image_id, direction=direction)
        if moved:
            log_action(
                who=who,
                action="catalog.image.move",
                object_type=IMAGE,
                object_id=image_id,
                object_repr=product_name,
                detail={"direction": direction},
            )
    return moved
