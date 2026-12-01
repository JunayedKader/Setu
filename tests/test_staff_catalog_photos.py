"""ADM-5 photos on /staff/catalog/: upload (JPEG, PNG or WebP, at most 5 MB, checked by content),
replace, delete, reorder (the first is primary, CAT-2) and alt text. Thumbnails stay a Celery
task (CAT-7); a replaced or deleted photo's files leave storage after commit."""

from __future__ import annotations

from io import BytesIO

import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from PIL import Image
from pytest_django import DjangoCaptureOnCommitCallbacks

from apps.accounts.models import User
from apps.catalog import services
from apps.catalog.models import Product, ProductImage
from apps.staff.models import StaffAction
from tests import factories as f

pytestmark = pytest.mark.django_db

HTMX = {"HX-Request": "true"}


@pytest.fixture
def staff() -> Client:
    client = Client()
    client.force_login(f.UserFactory.create(role=User.Role.STAFF))
    return client


def _photo(
    fmt: str = "JPEG", name: str | None = None, size: tuple[int, int] = (60, 40)
) -> SimpleUploadedFile:
    buffer = BytesIO()
    Image.new("RGB", size, "teal").save(buffer, fmt)
    return SimpleUploadedFile(name or f"photo.{fmt.lower()}", buffer.getvalue())


def _upload(
    staff: Client, product: Product, upload: SimpleUploadedFile, alt: str = "Front"
) -> object:
    return staff.post(
        f"/staff/catalog/products/{product.pk}/photos/", {"image": upload, "alt_text": alt}
    )


def _images(product: Product) -> list[ProductImage]:
    return list(product.images.order_by("position", "pk"))


class TestUpload:
    @pytest.mark.parametrize(
        ("fmt", "extension"), [("JPEG", ".jpg"), ("PNG", ".png"), ("WEBP", ".webp")]
    )
    def test_accepts_jpeg_png_and_webp(
        self,
        staff: Client,
        fmt: str,
        extension: str,
        django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
    ) -> None:
        product = f.ProductFactory.create()

        with django_capture_on_commit_callbacks(execute=True):
            response = _upload(staff, product, _photo(fmt, name="My Photo.bin"))

        assert response.status_code == 302  # type: ignore[attr-defined]
        image = ProductImage.objects.get(product=product)
        assert str(image.image.name).endswith(extension)  # named by its real format
        assert image.alt_text == "Front"
        assert image.thumbnail  # made by the task after commit (CAT-7)
        entry = StaffAction.objects.get(action="catalog.image.upload")
        assert entry.detail["product_id"] == product.pk

    def test_new_photos_go_last(self, staff: Client) -> None:
        product = f.ProductFactory.create()

        for alt in ("one", "two", "three"):
            _upload(staff, product, _photo(), alt)

        assert [(i.alt_text, i.position) for i in _images(product)] == [
            ("one", 0),
            ("two", 1),
            ("three", 2),
        ]

    def test_refuses_a_gif(self, staff: Client) -> None:
        product = f.ProductFactory.create()

        response = _upload(staff, product, _photo("GIF"))

        assert response.status_code == 400  # type: ignore[attr-defined]
        assert "JPEG, PNG or WebP" in response.content.decode()  # type: ignore[attr-defined]
        assert not ProductImage.objects.exists() and not StaffAction.objects.exists()

    def test_refuses_a_file_that_only_looks_like_a_photo(self, staff: Client) -> None:
        product = f.ProductFactory.create()

        response = _upload(staff, product, SimpleUploadedFile("photo.jpg", b"<?php echo 1; ?>"))

        assert response.status_code == 400  # type: ignore[attr-defined]
        assert "isn&#x27;t a photo" in response.content.decode()  # type: ignore[attr-defined]

    def test_refuses_more_than_5_mb(self, staff: Client) -> None:
        product = f.ProductFactory.create()
        big = _photo("PNG")
        big = SimpleUploadedFile("big.png", big.read() + b"\0" * (5 * 1024 * 1024))

        response = _upload(staff, product, big)

        assert response.status_code == 400  # type: ignore[attr-defined]
        assert "larger than 5 MB" in response.content.decode()  # type: ignore[attr-defined]

    def test_refuses_too_many_pixels(self, monkeypatch: pytest.MonkeyPatch, staff: Client) -> None:
        monkeypatch.setattr(services, "MAX_IMAGE_PIXELS", 100)
        product = f.ProductFactory.create()

        response = _upload(staff, product, _photo(size=(20, 20)))

        assert response.status_code == 400  # type: ignore[attr-defined]

    def test_needs_alt_text(self, staff: Client) -> None:
        product = f.ProductFactory.create()

        assert _upload(staff, product, _photo(), alt="").status_code == 400  # type: ignore[attr-defined]


class TestReorder:
    def _three(self) -> tuple[Product, list[ProductImage]]:
        product = f.ProductFactory.create()
        images = [
            f.ProductImageFactory.create(product=product, position=p, alt_text=str(p))
            for p in range(3)
        ]
        return product, images

    def test_move_up_makes_the_photo_primary(self, staff: Client, client: Client) -> None:
        product, images = self._three()
        f.VariantFactory.create(product=product)

        staff.post(f"/staff/catalog/photos/{images[1].pk}/move/up/")

        assert [i.alt_text for i in _images(product)] == ["1", "0", "2"]
        assert [i.position for i in _images(product)] == [0, 1, 2]
        page = client.get(f"/products/{product.slug}/").context["product"]
        assert page.primary_image.pk == images[1].pk
        assert StaffAction.objects.get(action="catalog.image.move").detail == {"direction": "up"}

    def test_move_down(self, staff: Client) -> None:
        product, images = self._three()

        staff.post(f"/staff/catalog/photos/{images[0].pk}/move/down/")

        assert [i.alt_text for i in _images(product)] == ["1", "0", "2"]

    def test_first_cant_move_up_and_nothing_is_logged(self, staff: Client) -> None:
        product, images = self._three()

        staff.post(f"/staff/catalog/photos/{images[0].pk}/move/up/")

        assert [i.alt_text for i in _images(product)] == ["0", "1", "2"]
        assert not StaffAction.objects.exists()

    def test_htmx_gets_only_the_photo_list(self, staff: Client) -> None:
        _, images = self._three()

        response = staff.post(f"/staff/catalog/photos/{images[2].pk}/move/up/", headers=HTMX)

        body = response.content.decode()
        assert response.status_code == 200
        assert 'id="photos"' in body
        assert "<html" not in body

    def test_bad_direction_is_404(self, staff: Client) -> None:
        _, images = self._three()

        assert staff.post(f"/staff/catalog/photos/{images[0].pk}/move/left/").status_code == 404


class TestEditReplaceDelete:
    def test_alt_text(self, staff: Client) -> None:
        image = f.ProductImageFactory.create(alt_text="old")

        staff.post(f"/staff/catalog/photos/{image.pk}/", {"alt_text": "Back view"})

        image.refresh_from_db()
        assert image.alt_text == "Back view"
        assert StaffAction.objects.get(action="catalog.image.update").detail == {
            "changes": {"alt_text": ["old", "Back view"]}
        }

    def test_replace_removes_the_old_files_after_commit(
        self, staff: Client, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
    ) -> None:
        image = f.ProductImageFactory.create(position=2, alt_text="Keep me")
        services.generate_thumbnail(image_id=image.pk)
        image.refresh_from_db()
        old_original, old_thumb = str(image.image.name), str(image.thumbnail.name)
        assert default_storage.exists(old_original) and default_storage.exists(old_thumb)

        with django_capture_on_commit_callbacks(execute=True):
            staff.post(f"/staff/catalog/photos/{image.pk}/replace/", {"image": _photo("PNG")})

        image.refresh_from_db()
        assert str(image.image.name) != old_original and str(image.image.name).endswith(".png")
        assert (image.alt_text, image.position) == ("Keep me", 2)
        assert image.thumbnail and str(image.thumbnail.name) != old_thumb  # rebuilt by the task
        assert not default_storage.exists(old_original)
        assert not default_storage.exists(old_thumb)
        assert StaffAction.objects.get(action="catalog.image.replace").detail == {
            "old_file": old_original
        }

    def test_a_refused_replacement_keeps_everything(self, staff: Client) -> None:
        image = f.ProductImageFactory.create()
        name = str(image.image.name)

        response = staff.post(
            f"/staff/catalog/photos/{image.pk}/replace/", {"image": _photo("GIF")}
        )

        assert response.status_code == 400
        image.refresh_from_db()
        assert image.image.name == name and default_storage.exists(name)

    def test_delete_closes_the_gap_and_removes_the_files(
        self, staff: Client, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
    ) -> None:
        product = f.ProductFactory.create()
        first = f.ProductImageFactory.create(product=product, position=0)
        second = f.ProductImageFactory.create(product=product, position=1)
        name = str(first.image.name)

        with django_capture_on_commit_callbacks(execute=True):
            response = staff.post(f"/staff/catalog/photos/{first.pk}/delete/")

        assert response["Location"] == f"/staff/catalog/products/{product.pk}/"
        assert [(i.pk, i.position) for i in _images(product)] == [(second.pk, 0)]
        assert not default_storage.exists(name)
        assert StaffAction.objects.filter(
            action="catalog.image.delete", object_id=str(first.pk)
        ).exists()


class TestFileCleanup:
    def test_nothing_is_removed_if_the_transaction_rolls_back(
        self, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
    ) -> None:
        from django.db import transaction

        image = f.ProductImageFactory.create()
        name = str(image.image.name)
        with (
            django_capture_on_commit_callbacks(execute=True) as callbacks,
            pytest.raises(RuntimeError),
            transaction.atomic(),
        ):
            services.delete_image(image_id=image.pk)
            raise RuntimeError("boom")

        assert callbacks == []
        assert ProductImage.objects.filter(pk=image.pk).exists()
        assert default_storage.exists(name)

    def test_deleting_a_product_in_the_admin_removes_its_photo_files(
        self, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
    ) -> None:
        image = f.ProductImageFactory.create()
        name = str(image.image.name)

        with django_capture_on_commit_callbacks(execute=True):
            image.product.delete()  # cascade, as the admin does for a never-ordered product

        assert not default_storage.exists(name)

    def test_a_stale_thumbnail_task_doesnt_overwrite_a_replaced_photo(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        image = f.ProductImageFactory.create()
        old_stem = str(image.image.name).rsplit("/", 1)[-1].rsplit(".", 1)[0]
        newer = default_storage.save("products/newer.jpg", ContentFile(_photo().read()))
        real = services.make_thumbnail_bytes

        def replaced_meanwhile(source: object) -> bytes:
            data = real(source)  # type: ignore[arg-type]
            ProductImage.objects.filter(pk=image.pk).update(image=newer)  # staff replaced it
            return data

        monkeypatch.setattr(services, "make_thumbnail_bytes", replaced_meanwhile)

        assert services.generate_thumbnail(image_id=image.pk) is False
        image.refresh_from_db()
        assert not image.thumbnail  # the newer photo's own task makes its thumbnail
        assert not default_storage.exists(f"products/thumbs/{old_stem}_400.jpg")
