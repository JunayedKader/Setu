"""ADM-4: every admin add, change and delete is written to the staff action log."""

import pytest
from django.test import Client

from apps.accounts.models import User
from apps.catalog.models import Category
from apps.staff.models import StaffAction
from tests import factories as f

pytestmark = pytest.mark.django_db


@pytest.fixture
def staff(client: Client) -> Client:
    client.force_login(f.UserFactory.create(role=User.Role.STAFF, email="clerk@example.com"))
    return client


def test_adding_in_the_admin_is_logged(staff: Client) -> None:
    staff.post("/admin/catalog/category/add/", {"name": "Lamps", "slug": "lamps"})

    category = Category.objects.get(slug="lamps")
    entry = StaffAction.objects.get()
    assert (entry.action, entry.object_type, entry.object_id, entry.object_repr) == (
        "admin.add",
        "catalog.category",
        str(category.pk),
        "Lamps",
    )
    assert entry.actor_email == "clerk@example.com"
    assert entry.actor is not None and entry.actor.email == "clerk@example.com"


def test_changing_logs_which_fields(staff: Client) -> None:
    category = f.CategoryFactory.create(name="Lamps", slug="lamps")

    staff.post(
        f"/admin/catalog/category/{category.pk}/change/", {"name": "Lights", "slug": "lamps"}
    )

    entry = StaffAction.objects.get()
    assert entry.action == "admin.change"
    assert entry.detail == {"message": [{"changed": {"fields": ["Name"]}}]}


def test_deleting_is_logged_before_the_row_goes(staff: Client) -> None:
    category = f.CategoryFactory.create(name="Lamps")

    staff.post(f"/admin/catalog/category/{category.pk}/delete/", {"post": "yes"})

    assert not Category.objects.exists()
    entry = StaffAction.objects.get()
    assert (entry.action, entry.object_repr) == ("admin.delete", "Lamps")


def test_bulk_delete_logs_each_row(staff: Client) -> None:
    a, b = f.CategoryFactory.create(), f.CategoryFactory.create()

    staff.post(
        "/admin/catalog/category/",
        {"action": "delete_selected", "_selected_action": [a.pk, b.pk], "post": "yes"},
    )

    assert sorted(StaffAction.objects.values_list("object_id", flat=True)) == sorted(
        [str(a.pk), str(b.pk)]
    )


def test_stock_adjustment_is_logged(staff: Client) -> None:
    variant = f.VariantFactory.create(stock=2)

    staff.post(
        "/admin/inventory/stockadjustment/add/",
        {"variant": variant.pk, "delta": 3, "reason": "restock from supplier"},
    )

    variant.refresh_from_db()
    assert variant.stock == 5
    entry = StaffAction.objects.get()
    assert (entry.action, entry.object_type) == ("admin.add", "inventory.stockadjustment")


def test_a_refused_form_logs_nothing(staff: Client) -> None:
    variant = f.VariantFactory.create(stock=2)

    staff.post(
        "/admin/inventory/stockadjustment/add/", {"variant": variant.pk, "delta": -5, "reason": "x"}
    )

    assert not StaffAction.objects.exists()


def test_the_log_is_read_only_for_admins_too(client: Client) -> None:
    client.force_login(f.UserFactory.create(role=User.Role.ADMIN))
    client.post("/admin/catalog/category/add/", {"name": "Lamps", "slug": "lamps"})
    entry = StaffAction.objects.get()

    assert client.get("/admin/staff/staffaction/").status_code == 200
    assert client.get(f"/admin/staff/staffaction/{entry.pk}/change/").status_code == 200
    delete = client.post(f"/admin/staff/staffaction/{entry.pk}/delete/", {"post": "yes"})
    assert delete.status_code == 403
    assert StaffAction.objects.filter(pk=entry.pk).exists()
