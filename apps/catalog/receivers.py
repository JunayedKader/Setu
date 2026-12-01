"""Signal receivers for the catalog."""

from typing import Any

from django.db.models.signals import post_delete
from django.dispatch import receiver

from apps.catalog import services
from apps.catalog.models import ProductImage


@receiver(post_delete, sender=ProductImage, dispatch_uid="catalog.image_files_cleanup")
def remove_deleted_image_files(
    sender: type[ProductImage], instance: ProductImage, **_: Any
) -> None:
    """ADM-5: a deleted photo's original and thumbnail leave object storage after commit.

    A signal rather than a service call, so every way a photo row goes covers it: the staff
    pages, the admin's inline delete, and a never-ordered product deleted in the admin.
    """
    services.remove_files_after_commit([instance.image.name, instance.thumbnail.name])
