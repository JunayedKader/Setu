"""ADM-5 (owner decision 2026-12-01): an Admin can delete a product that was never ordered, on
the website. Its variants, photos (and files), cart lines and stock adjustments go with it; the
action log keeps a copy of the stock history. Anything ever ordered stays (deactivate instead).
Staff can't delete."""

import pytest
from django.core.files.storage import default_storage
from django.db import transaction
from django.test import Client
from pytest_django import DjangoCaptureOnCommitCallbacks

from apps.accounts.models import User
from apps.cart.models import CartItem
from apps.catalog import services
from apps.catalog.models import Product, ProductImage, Variant
from apps.inventory import services as inventory_services
from apps.inventory.models import StockAdjustment
from apps.staff.models import StaffAction
from tests import factories as f

pytestmark = pytest.mark.django_db


def _client(role: str, email: str = "boss@example.com") -> Client:
    client = Client()
    client.force_login(f.UserFactory.create(role=role, email=email))
    return client


@pytest.fixture
def admin() -> Client:
    return _client(User.Role.ADMIN)


def _stocked_product() -> Product:
    """A never-ordered product with two variants, stock history, a photo and a cart line."""
    product = f.ProductFactory.create(name="Test Lamp", slug="test-lamp")
    for sku in ("LAMP-1", "LAMP-2"):
        variant = f.VariantFactory.create(product=product, sku=sku, stock=0)
        inventory_services.adjust_stock(
            variant_id=variant.pk, delta=4, reason="Delivery", actor="clerk@example.com"
        )
    f.ProductImageFactory.create(product=product)
    f.CartItemFactory.create(variant=product.variants.first())
    return product


class TestAdminDeletes:
    def test_confirm_page_says_what_goes(self, admin: Client) -> None:
        product = _stocked_product()

        body = admin.get(f"/staff/catalog/products/{product.pk}/delete/").content.decode()

        assert "2 variants" in body and "1 photo," in body and "2 stock changes" in body
        assert Product.objects.filter(pk=product.pk).exists()  # GET changes nothing

    def test_deletes_a_never_ordered_product_with_everything_it_owns(
        self, admin: Client, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
    ) -> None:
        product = _stocked_product()
        photo = str(ProductImage.objects.get(product=product).image.name)

        with django_capture_on_commit_callbacks(execute=True):
            response = admin.post(f"/staff/catalog/products/{product.pk}/delete/")

        assert response["Location"] == "/staff/catalog/products/"
        assert not Product.objects.filter(pk=product.pk).exists()
        assert not Variant.objects.filter(sku__startswith="LAMP-").exists()
        assert not ProductImage.objects.exists() and not CartItem.objects.exists()
        assert not StockAdjustment.objects.exists()
        assert not default_storage.exists(photo)

    def test_the_log_keeps_the_stock_history(self, admin: Client) -> None:
        product = _stocked_product()

        admin.post(f"/staff/catalog/products/{product.pk}/delete/")

        entry = StaffAction.objects.get(action="catalog.product.delete")
        assert (entry.object_repr, entry.actor_email) == ("Test Lamp", "boss@example.com")
        assert entry.detail["slug"] == "test-lamp"
        assert entry.detail["skus"] == ["LAMP-1", "LAMP-2"]
        assert len(entry.detail["files"]) == 1
        assert [
            (a["delta"], a["reason"], a["actor"]) for a in entry.detail["stock_adjustments"]
        ] == [
            (4, "Delivery", "clerk@example.com"),
            (4, "Delivery", "clerk@example.com"),
        ]

    def test_a_product_with_no_variants_can_be_deleted(self, admin: Client) -> None:
        product = f.ProductFactory.create()

        admin.post(f"/staff/catalog/products/{product.pk}/delete/")

        assert not Product.objects.filter(pk=product.pk).exists()

    @pytest.mark.parametrize("used_by", ["order line", "stock reservation"])
    def test_an_ordered_product_is_kept_untouched(self, admin: Client, used_by: str) -> None:
        product = _stocked_product()
        ordered = product.variants.get(sku="LAMP-2")
        if used_by == "order line":
            f.OrderItemFactory.create(variant=ordered)
        else:
            f.StockReservationFactory.create(variant=ordered)

        response = admin.post(f"/staff/catalog/products/{product.pk}/delete/", follow=True)

        assert "Not deleted: this product has been ordered" in response.content.decode()
        assert Product.objects.filter(pk=product.pk).exists()
        assert product.variants.count() == 2 and product.images.count() == 1
        assert StockAdjustment.objects.count() == 2  # restored by the rollback
        assert CartItem.objects.count() == 1
        assert not StaffAction.objects.exists()

    def test_unknown_product_is_404(self, admin: Client) -> None:
        assert admin.get("/staff/catalog/products/999999/delete/").status_code == 404
        assert admin.post("/staff/catalog/products/999999/delete/").status_code == 404

    def test_admins_see_the_delete_link(self, admin: Client) -> None:
        product = f.ProductFactory.create()

        body = admin.get(f"/staff/catalog/products/{product.pk}/").content.decode()

        assert f"/staff/catalog/products/{product.pk}/delete/" in body


class TestNobodyElseDeletes:
    @pytest.mark.parametrize("method", ["get", "post"])
    def test_staff_get_403(self, method: str) -> None:
        product = _stocked_product()
        staff = _client(User.Role.STAFF, "clerk2@example.com")

        response = getattr(staff, method)(f"/staff/catalog/products/{product.pk}/delete/")

        assert response.status_code == 403
        assert Product.objects.filter(pk=product.pk).exists()
        assert not StaffAction.objects.exists()

    def test_staff_dont_see_the_delete_link(self) -> None:
        product = f.ProductFactory.create()
        staff = _client(User.Role.STAFF, "clerk2@example.com")

        body = staff.get(f"/staff/catalog/products/{product.pk}/").content.decode()

        assert "/delete/" not in body and "data-admin-delete" not in body

    def test_customers_get_403_and_visitors_the_login(self, client: Client) -> None:
        product = f.ProductFactory.create()
        url = f"/staff/catalog/products/{product.pk}/delete/"

        assert _client(User.Role.CUSTOMER, "c@example.com").post(url).status_code == 403
        response = client.post(url)
        assert response.status_code == 302
        assert response["Location"].startswith("/accounts/login/")
        assert Product.objects.filter(pk=product.pk).exists()


class TestService:
    def test_a_rollback_keeps_everything(
        self, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
    ) -> None:
        product = _stocked_product()
        photo = str(ProductImage.objects.get(product=product).image.name)

        with (
            django_capture_on_commit_callbacks(execute=True) as callbacks,
            pytest.raises(RuntimeError),
            transaction.atomic(),
        ):
            services.delete_product(product_id=product.pk)
            raise RuntimeError("boom")

        assert callbacks == []
        assert Product.objects.filter(pk=product.pk).exists()
        assert StockAdjustment.objects.count() == 2
        assert default_storage.exists(photo)

    def test_stock_is_never_written(self) -> None:
        # delete_adjustments only removes history rows; it doesn't add the units back or take them.
        variant = f.VariantFactory.create(stock=0)
        inventory_services.adjust_stock(variant_id=variant.pk, delta=3, reason="x", actor="a")

        with transaction.atomic():
            removed = inventory_services.delete_adjustments(variant_ids=[variant.pk])
            variant.refresh_from_db()
            assert variant.stock == 3
            transaction.set_rollback(True)

        assert [r["delta"] for r in removed] == [3]
