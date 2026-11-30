"""`manage.py seed` (make seed): the demo product plus the Phase 3 demo catalog."""

import pytest
from django.core.management import call_command
from django.db.models import Sum
from pytest_django import DjangoCaptureOnCommitCallbacks

from apps.catalog import seed_data, services
from apps.catalog.models import Category, Product, ProductImage, Variant
from apps.catalog.templatetags.money import taka
from apps.inventory.models import StockAdjustment

pytestmark = pytest.mark.django_db

SEEDED_PRODUCTS = sum(len(c.products) for c in seed_data.CATEGORIES)


def test_demo_product_has_logged_stock() -> None:
    call_command("seed")
    variant = Variant.objects.get(sku=services.DEMO_SKU)
    assert variant.stock == services.DEMO_STOCK
    assert StockAdjustment.objects.get(variant=variant).delta == variant.stock


def test_seed_creates_the_demo_catalog(
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        call_command("seed")

    assert 45 <= SEEDED_PRODUCTS <= 55  # PLAN.md: ~50 products
    assert Product.objects.count() == SEEDED_PRODUCTS + 1  # + the demo product
    # ~6 product categories, in a tree no deeper than 2 levels (CAT-1).
    leaf_categories = Category.objects.filter(products__isnull=False).distinct().count()
    assert 5 <= leaf_categories <= 7
    assert not Category.objects.filter(parent__parent__isnull=False).exists()
    assert Category.objects.filter(parent__isnull=False).exists()
    # Every CAT-5 stock state is represented, so filters and labels have something to show.
    states = {v.availability for v in Variant.objects.all()}
    assert states == set(Variant.Availability)
    assert Variant.objects.filter(compare_at_price_paisa__isnull=False).exists()
    # Every seeded product has at least one image, and each got a thumbnail (CAT-7).
    assert not Product.objects.filter(images__isnull=True).exclude(slug="setu-demo-phone").exists()
    assert not ProductImage.objects.filter(thumbnail="").exists()


def test_all_seeded_stock_is_logged() -> None:
    call_command("seed")
    total_stock = Variant.objects.aggregate(total=Sum("stock"))["total"]
    assert StockAdjustment.objects.aggregate(total=Sum("delta"))["total"] == total_stock


def test_seed_is_idempotent() -> None:
    call_command("seed")
    counts = (Product.objects.count(), Variant.objects.count(), ProductImage.objects.count())
    adjustments = StockAdjustment.objects.count()

    call_command("seed")

    assert (Product.objects.count(), Variant.objects.count(), ProductImage.objects.count()) == (
        counts
    )
    assert StockAdjustment.objects.count() == adjustments


@pytest.mark.parametrize(
    ("paisa", "shown"),
    [
        (125_000, "৳1,250"),
        (0, "৳0"),
        (12_345_650, "৳123,456.50"),
        (-6_000, "-৳60"),
        ("125000", "৳1,250"),  # string values from templates/context
        ("not a number", ""),
        (None, ""),
    ],
)
def test_taka_filter(paisa: int | str | None, shown: str) -> None:
    assert taka(paisa) == shown
