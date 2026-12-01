"""ADM-5 acceptance, start to finish on the website: staff create a product with two variants and
a photo, change its price and stock, and deactivate it. Each step is in the action log, and a
customer sees each change."""

from io import BytesIO

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from PIL import Image
from pytest_django import DjangoCaptureOnCommitCallbacks

from apps.accounts.models import User
from apps.catalog.models import Product
from apps.staff.models import StaffAction
from tests import factories as f

pytestmark = pytest.mark.django_db


def _jpeg() -> SimpleUploadedFile:
    buffer = BytesIO()
    Image.new("RGB", (800, 600), "navy").save(buffer, "JPEG")
    return SimpleUploadedFile("front.jpg", buffer.getvalue(), content_type="image/jpeg")


def test_staff_manage_a_product_from_creation_to_deactivation(
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    category = f.CategoryFactory.create(name="Shirts", slug="shirts")
    staff = Client()
    staff.force_login(f.UserFactory.create(role=User.Role.STAFF, email="clerk@example.com"))
    shopper = Client()

    # 1. Product: not on sale yet, it has no variant.
    staff.post(
        "/staff/catalog/products/new/",
        {
            "name": "Oxford Shirt",
            "description": "Cotton.",
            "category": category.pk,
            "is_active": "on",
        },
    )
    product = Product.objects.get(slug="oxford-shirt")
    assert shopper.get("/products/oxford-shirt/").status_code == 404

    # 2. Two variants, no stock yet.
    for sku, size in (("OXF-M", "M"), ("OXF-L", "L")):
        staff.post(
            f"/staff/catalog/products/{product.pk}/variants/new/",
            {"sku": sku, "size": size, "colour": "White", "price": "1800"},
        )
    medium, large = product.variants.get(sku="OXF-M"), product.variants.get(sku="OXF-L")
    page = shopper.get("/products/oxford-shirt/").content.decode()
    assert "৳1,800" in page and "Out of stock" in page

    # 3. A photo; its thumbnail is made after commit.
    with django_capture_on_commit_callbacks(execute=True):
        staff.post(
            f"/staff/catalog/products/{product.pk}/photos/",
            {"image": _jpeg(), "alt_text": "Oxford shirt, front"},
        )
    image = product.images.get()
    assert image.thumbnail
    assert 'alt="Oxford shirt, front"' in shopper.get("/products/oxford-shirt/").content.decode()

    # 4. Change the price (with a sale) and add stock.
    staff.post(
        f"/staff/catalog/variants/{medium.pk}/",
        {
            "sku": "OXF-M",
            "size": "M",
            "colour": "White",
            "price": "1500",
            "compare_at_price": "1800",
        },
    )
    staff.post(
        f"/staff/catalog/variants/{medium.pk}/stock/", {"change": "12", "reason": "Delivery"}
    )
    staff.post(f"/staff/catalog/variants/{large.pk}/stock/", {"change": "3", "reason": "Delivery"})
    page = shopper.get("/products/oxford-shirt/").content.decode()
    assert "৳1,500" in page and "<s>৳1,800</s>" in page
    assert "In stock" in page and "Only 3 left" in page
    assert shopper.post("/cart/add/", {"variant_id": medium.pk, "quantity": 2}).status_code == 302

    # 5. Deactivate: gone for customers, and out of the cart on the next view.
    staff.post(f"/staff/catalog/products/{product.pk}/deactivate/")
    assert shopper.get("/products/oxford-shirt/").status_code == 404
    assert "Oxford Shirt" not in shopper.get("/").content.decode()
    assert "no longer available" in shopper.get("/cart/").content.decode()

    # Every step is in the action log, by this staff member, in order.
    log = list(StaffAction.objects.order_by("pk").values_list("action", "actor_email"))
    assert [action for action, _ in log] == [
        "catalog.product.create",
        "catalog.variant.create",
        "catalog.variant.create",
        "catalog.image.upload",
        "catalog.variant.update",
        "inventory.adjust",
        "inventory.adjust",
        "catalog.product.deactivate",
    ]
    assert {email for _, email in log} == {"clerk@example.com"}
    price_change = StaffAction.objects.get(action="catalog.variant.update").detail["changes"]
    assert price_change == {
        "price_paisa": [180_000, 150_000],
        "compare_at_price_paisa": [None, 180_000],
    }
