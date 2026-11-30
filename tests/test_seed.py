"""`manage.py seed` (make seed)."""

import pytest
from django.core.management import call_command

from apps.catalog.models import Category, Product, Variant
from apps.catalog.templatetags.money import taka
from apps.inventory.models import StockAdjustment

pytestmark = pytest.mark.django_db


def test_seed_creates_one_of_each_with_logged_stock() -> None:
    call_command("seed")

    assert (Category.objects.count(), Product.objects.count(), Variant.objects.count()) == (1, 1, 1)
    variant = Variant.objects.get()
    assert variant.stock > 0
    assert StockAdjustment.objects.get(variant=variant).delta == variant.stock


def test_seed_is_idempotent() -> None:
    call_command("seed")
    call_command("seed")

    assert Variant.objects.count() == 1
    assert StockAdjustment.objects.count() == 1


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
