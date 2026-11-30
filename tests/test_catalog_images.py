"""CAT-7: thumbnails are made by a Celery task after upload."""

from __future__ import annotations

from io import BytesIO

import pytest
from django.core.files.base import ContentFile
from PIL import Image
from pytest_django import DjangoCaptureOnCommitCallbacks

from apps.catalog import services, tasks
from apps.catalog.models import ProductImage
from tests import factories as f

pytestmark = pytest.mark.django_db


def _image_file(size: tuple[int, int], mode: str = "RGB", fmt: str = "JPEG") -> ContentFile[bytes]:
    buffer = BytesIO()
    colour = (255, 0, 0, 0) if mode == "RGBA" else "red"
    Image.new(mode, size, colour).save(buffer, fmt)
    return ContentFile(buffer.getvalue(), name=f"photo.{fmt.lower()}")


def _open(image: ProductImage) -> Image.Image:
    with image.thumbnail.open("rb") as fh:
        im = Image.open(fh)
        im.load()
    return im


def test_upload_queues_a_thumbnail_after_commit(
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    product = f.ProductFactory.create()
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        image = services.add_product_image(product_id=product.pk, image=_image_file((1200, 600)))
        assert not ProductImage.objects.get(pk=image.pk).thumbnail  # not in the request
    assert len(callbacks) == 1
    image.refresh_from_db()
    thumb = _open(image)
    assert thumb.format == "JPEG"
    assert thumb.size == (400, 200)  # longest side 400, aspect ratio kept


def test_small_images_are_not_enlarged() -> None:
    image = f.ProductImageFactory.create(image=_image_file((120, 80)))
    assert services.generate_thumbnail(image_id=image.pk)
    image.refresh_from_db()
    assert _open(image).size == (120, 80)


def test_transparent_png_gets_a_white_background() -> None:
    image = f.ProductImageFactory.create(image=_image_file((50, 50), mode="RGBA", fmt="PNG"))
    services.generate_thumbnail(image_id=image.pk)
    image.refresh_from_db()
    thumb = _open(image)
    assert thumb.mode == "RGB"
    assert thumb.getpixel((25, 25)) == (255, 255, 255)


def test_rerunning_replaces_the_old_thumbnail_file() -> None:
    image = f.ProductImageFactory.create(image=_image_file((800, 800)))
    services.generate_thumbnail(image_id=image.pk)
    image.refresh_from_db()
    first = image.thumbnail.name
    assert first
    services.generate_thumbnail(image_id=image.pk)
    image.refresh_from_db()
    assert image.thumbnail.name != first
    assert not image.thumbnail.storage.exists(first)


def test_task_does_not_overwrite_other_fields() -> None:
    image = f.ProductImageFactory.create(image=_image_file((800, 800)), alt_text="old")
    ProductImage.objects.filter(pk=image.pk).update(alt_text="edited meanwhile")
    services.generate_thumbnail(image_id=image.pk)  # holds no stale copy of alt_text
    assert ProductImage.objects.get(pk=image.pk).alt_text == "edited meanwhile"


def test_deleted_image_is_skipped() -> None:
    assert tasks.generate_thumbnail(999_999) is False
    image = f.ProductImageFactory.create()
    assert image.image.name
    image.image.storage.delete(image.image.name)
    assert services.generate_thumbnail(image_id=image.pk) is False


def test_display_url_falls_back_to_the_original_until_the_thumbnail_exists() -> None:
    image = f.ProductImageFactory.create(image=_image_file((800, 800)))
    assert image.display_url == image.image.url
    services.generate_thumbnail(image_id=image.pk)
    image.refresh_from_db()
    assert image.display_url == image.thumbnail.url


def test_task_retries_when_storage_is_unreachable() -> None:
    assert OSError in tasks.generate_thumbnail.autoretry_for  # type: ignore[attr-defined]
