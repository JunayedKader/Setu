"""Django admin for the catalog: the depth rule, thumbnails, and stock only through inventory."""

from io import BytesIO

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from PIL import Image
from pytest_django import DjangoCaptureOnCommitCallbacks

from apps.catalog.models import Category, Product, ProductImage
from apps.inventory.models import StockAdjustment
from tests import factories as f

pytestmark = pytest.mark.django_db


@pytest.fixture
def staff_client(client: Client) -> Client:
    admin = f.UserFactory.create(email="boss@example.com", role="admin", is_superuser=True)
    client.force_login(admin)
    return client


def _jpeg() -> SimpleUploadedFile:
    buffer = BytesIO()
    Image.new("RGB", (900, 600), "blue").save(buffer, "JPEG")
    return SimpleUploadedFile("shot.jpg", buffer.getvalue(), content_type="image/jpeg")


def _product_form(category: Category, **extra: object) -> dict[str, object]:
    """POST data for the product add form with its two inlines (no variants, one image)."""
    return {
        "name": "Admin Phone",
        "slug": "admin-phone",
        "description": "Added in the admin.",
        "category": category.pk,
        "is_active": "on",
        "variants-TOTAL_FORMS": "0",
        "variants-INITIAL_FORMS": "0",
        "images-TOTAL_FORMS": "1",
        "images-INITIAL_FORMS": "0",
        "images-0-alt_text": "front",
        "images-0-position": "0",
        **extra,
    }


def test_admin_rejects_a_third_category_level(staff_client: Client) -> None:
    top = f.CategoryFactory.create(slug="electronics")
    child = f.CategoryFactory.create(slug="phones", parent=top)
    response = staff_client.post(
        "/admin/catalog/category/add/", {"name": "Android", "slug": "android", "parent": child.pk}
    )
    assert response.status_code == 200  # form redisplayed with an error
    assert not Category.objects.filter(slug="android").exists()


def test_admin_image_upload_gets_a_thumbnail(
    staff_client: Client, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
) -> None:
    category = f.CategoryFactory.create()
    with django_capture_on_commit_callbacks(execute=True):
        response = staff_client.post(
            "/admin/catalog/product/add/", _product_form(category, **{"images-0-image": _jpeg()})
        )
    assert response.status_code == 302, response.content.decode()[:2000]
    image = ProductImage.objects.get(product__slug="admin-phone")
    assert image.thumbnail


def test_admin_cannot_edit_stock_on_a_variant(staff_client: Client) -> None:
    variant = f.VariantFactory.create(stock=7)
    staff_client.post(
        f"/admin/catalog/variant/{variant.pk}/change/",
        {"product": variant.product_id, "sku": variant.sku, "attributes": "{}",
         "price_paisa": variant.price_paisa, "stock": 999},
    )  # fmt: skip
    variant.refresh_from_db()
    assert variant.stock == 7


def test_stock_adjustment_goes_through_inventory(staff_client: Client) -> None:
    variant = f.VariantFactory.create(stock=7)
    response = staff_client.post(
        "/admin/inventory/stockadjustment/add/",
        {"variant": variant.pk, "delta": "-3", "reason": "damaged in storage"},
    )
    assert response.status_code == 302
    variant.refresh_from_db()
    assert variant.stock == 4
    log = StockAdjustment.objects.get(variant=variant)
    assert (log.delta, log.reason, log.actor) == (-3, "damaged in storage", "boss@example.com")


def test_stock_adjustment_cannot_go_below_zero(staff_client: Client) -> None:
    variant = f.VariantFactory.create(stock=2)
    response = staff_client.post(
        "/admin/inventory/stockadjustment/add/",
        {"variant": variant.pk, "delta": "-5", "reason": "oops"},
    )
    assert response.status_code == 200
    assert "Only 2 in stock" in response.content.decode()
    variant.refresh_from_db()
    assert variant.stock == 2
    assert not StockAdjustment.objects.exists()


def test_stock_adjustments_are_read_only(staff_client: Client) -> None:
    log = f.StockAdjustmentFactory.create()
    assert (
        staff_client.post(
            f"/admin/inventory/stockadjustment/{log.pk}/delete/", {"post": "yes"}
        ).status_code
        == 403
    )
    assert StockAdjustment.objects.filter(pk=log.pk).exists()


def test_search_vector_is_not_editable(staff_client: Client) -> None:
    product = f.ProductFactory.create()
    body = staff_client.get(f"/admin/catalog/product/{product.pk}/change/").content.decode()
    assert "search_vector" not in body
    assert Product.objects.filter(pk=product.pk).exists()
