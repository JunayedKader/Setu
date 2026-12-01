"""ADM-4 / SPEC §2: Staff vs Admin permissions, the admin, and who may open the staff pages."""

import pytest
from django.contrib import admin
from django.contrib.auth.models import Group
from django.test import Client

from apps.accounts.models import User
from apps.accounts.permissions import STAFF_PERMISSIONS
from apps.staff.models import StaffAction
from config.admin import LoggedModelAdmin
from tests import factories as f
from tests.accounts_helpers import STRONG_PASSWORD

pytestmark = pytest.mark.django_db

R = User.Role

# Admin pages a Staff user may open, and the ones only an Admin may (SPEC §2: no passwords,
# no payment data).
STAFF_ADMIN_PAGES = [
    "/admin/",
    "/admin/catalog/category/",
    "/admin/catalog/product/",
    "/admin/catalog/product/add/",
    "/admin/catalog/variant/",
    "/admin/inventory/stockadjustment/",
    "/admin/inventory/stockadjustment/add/",
    "/admin/orders/order/",
]
ADMIN_ONLY_PAGES = [
    "/admin/accounts/user/",
    "/admin/accounts/user/add/",
    "/admin/payments/payment/",
    "/admin/payments/paymentevent/",
    "/admin/staff/staffaction/",
]


def _client(role: str, **extra: object) -> Client:
    client = Client()
    client.force_login(f.UserFactory.create(role=role, **extra))
    return client


class TestRolePermissions:
    def test_staff_hold_exactly_the_staff_permissions(self) -> None:
        staff = f.UserFactory.create(role=R.STAFF)

        assert all(staff.has_perm(p) for p in STAFF_PERMISSIONS)
        for perm in (
            "accounts.view_user",
            "accounts.change_user",
            "payments.view_payment",
            "payments.view_paymentevent",
            "staff.view_staffaction",
            "orders.change_order",
            "inventory.change_stockadjustment",
            "inventory.delete_stockadjustment",
        ):
            assert not staff.has_perm(perm), perm

    def test_admin_has_everything(self) -> None:
        boss = f.UserFactory.create(role=R.ADMIN)

        assert boss.has_perm("accounts.change_user")
        assert boss.has_perms(["payments.view_payment", "staff.view_staffaction"])
        assert boss.has_module_perms("payments")

    def test_customers_have_nothing(self) -> None:
        customer = f.UserFactory.create(role=R.CUSTOMER)

        assert not customer.has_perm("catalog.view_product")
        assert not customer.has_module_perms("catalog")

    def test_the_role_decides_not_the_superuser_flag(self) -> None:
        # is_superuser left over on a demoted account grants nothing beyond the staff set.
        demoted = f.UserFactory.create(role=R.STAFF, is_superuser=True)

        assert not demoted.has_perm("accounts.change_user")
        assert not demoted.has_module_perms("payments")

    def test_inactive_accounts_have_nothing(self) -> None:
        gone = f.UserFactory.create(role=R.ADMIN, is_active=False)

        assert not gone.has_perm("catalog.view_product")
        assert not gone.has_module_perms("catalog")

    def test_module_perms_follow_the_staff_set(self) -> None:
        staff = f.UserFactory.create(role=R.STAFF)

        assert {a for a in ("catalog", "inventory", "orders") if staff.has_module_perms(a)} == {
            "catalog",
            "inventory",
            "orders",
        }
        assert not any(staff.has_module_perms(a) for a in ("accounts", "payments", "staff"))


class TestAdminPages:
    @pytest.mark.parametrize("url", STAFF_ADMIN_PAGES)
    def test_staff_open_catalog_stock_and_order_pages(self, url: str) -> None:
        assert _client(R.STAFF).get(url).status_code == 200

    @pytest.mark.parametrize("url", ADMIN_ONLY_PAGES)
    def test_staff_cant_reach_admin_only_pages(self, url: str) -> None:
        assert _client(R.STAFF).get(url).status_code == 403

    @pytest.mark.parametrize("url", STAFF_ADMIN_PAGES + ADMIN_ONLY_PAGES)
    def test_admin_opens_everything(self, url: str) -> None:
        assert _client(R.ADMIN).get(url).status_code == 200

    @pytest.mark.parametrize("url", ["/admin/", "/admin/catalog/product/"])
    def test_customers_are_sent_to_the_admin_login(self, url: str) -> None:
        response = _client(R.CUSTOMER).get(url)

        assert response.status_code == 302
        assert response["Location"].startswith("/admin/login/")

    def test_staff_index_lists_only_their_sections(self) -> None:
        body = _client(R.STAFF).get("/admin/").content.decode()

        assert "/admin/catalog/product/" in body
        assert "/admin/inventory/stockadjustment/" in body
        assert "/admin/accounts/user/" not in body
        assert "/admin/payments/" not in body
        assert "/admin/staff/" not in body

    def test_staff_cant_open_someones_password_form(self) -> None:
        customer = f.UserFactory.create()

        url = f"/admin/accounts/user/{customer.pk}/password/"
        assert _client(R.STAFF).get(url).status_code == 403
        assert _client(R.ADMIN).get(url).status_code == 200

    def test_staff_cant_edit_or_delete_stock_adjustments(self) -> None:
        log = f.StockAdjustmentFactory.create()
        client = _client(R.STAFF)

        response = client.post(
            f"/admin/inventory/stockadjustment/{log.pk}/change/", {"delta": 999, "reason": "x"}
        )
        assert response.status_code == 403
        delete = client.post(f"/admin/inventory/stockadjustment/{log.pk}/delete/", {"post": "yes"})
        assert delete.status_code == 403

    def test_orders_are_read_only_for_everyone(self) -> None:
        order = f.OrderFactory.create()
        client = _client(R.ADMIN)

        assert client.get(f"/admin/orders/order/{order.pk}/change/").status_code == 200  # view
        assert client.get("/admin/orders/order/add/").status_code == 403
        assert (
            client.post(f"/admin/orders/order/{order.pk}/delete/", {"post": "yes"}).status_code
            == 403
        )
        # Each row links to the fulfilment view, where orders are moved.
        assert (
            f"/staff/orders/{order.number}/" in client.get("/admin/orders/order/").content.decode()
        )

    def test_payments_are_read_only_even_for_admins(self) -> None:
        payment = f.PaymentFactory.create()
        client = _client(R.ADMIN)

        assert client.get(f"/admin/payments/payment/{payment.pk}/change/").status_code == 200
        assert client.get("/admin/payments/payment/add/").status_code == 403
        delete = client.post(f"/admin/payments/payment/{payment.pk}/delete/", {"post": "yes"})
        assert delete.status_code == 403


class TestEveryAdminIsLogged:
    def test_every_registered_admin_uses_the_logging_base_class(self) -> None:
        unlogged = [
            model._meta.label
            for model, model_admin in admin.site._registry.items()
            if not isinstance(model_admin, LoggedModelAdmin)
        ]
        assert unlogged == []

    def test_groups_are_not_in_the_admin(self) -> None:
        # Roles decide everything; groups would grant nothing and only confuse.
        assert Group not in admin.site._registry


class TestStaffAccounts:
    def test_admin_creates_a_staff_account(self) -> None:
        client = _client(R.ADMIN, email="boss@example.com")

        response = client.post(
            "/admin/accounts/user/add/",
            {
                "email": "New.Staff@Example.com",
                "role": R.STAFF,
                "password1": STRONG_PASSWORD,
                "password2": STRONG_PASSWORD,
            },
        )

        assert response.status_code == 302
        user = User.objects.get(email="new.staff@example.com")
        assert user.role == R.STAFF and user.is_staff
        assert user.check_password(STRONG_PASSWORD)
        entry = StaffAction.objects.get(action="admin.add", object_type="accounts.user")
        assert (entry.actor_email, entry.object_repr) == ("boss@example.com", user.email)

    def test_email_must_be_unique_ignoring_case(self) -> None:
        f.UserFactory.create(email="taken@example.com")

        response = _client(R.ADMIN).post(
            "/admin/accounts/user/add/",
            {
                "email": "TAKEN@example.com",
                "role": R.STAFF,
                "password1": STRONG_PASSWORD,
                "password2": STRONG_PASSWORD,
            },
        )

        assert response.status_code == 200
        assert "An account with this email already exists." in response.content.decode()

    def test_admin_changes_a_role(self) -> None:
        staff = f.UserFactory.create(role=R.STAFF, email="clerk@example.com")

        response = _client(R.ADMIN).post(
            f"/admin/accounts/user/{staff.pk}/change/",
            {"email": "clerk@example.com", "role": R.CUSTOMER, "is_active": "on"},
        )

        assert response.status_code == 302
        staff.refresh_from_db()
        assert staff.role == R.CUSTOMER and not staff.is_staff
        assert StaffAction.objects.filter(action="admin.change", object_id=str(staff.pk)).exists()


STAFF_PAGES = [
    "/staff/orders/",
    "/staff/orders/{number}/",
    "/staff/orders/{number}/packing-slip/",
    "/staff/reports/sales/",
]


class TestStaffPages:
    @pytest.fixture
    def number(self) -> str:
        return f.OrderFactory.create().number

    @pytest.mark.parametrize("url", STAFF_PAGES)
    def test_visitors_are_sent_to_login(self, client: Client, url: str, number: str) -> None:
        response = client.get(url.format(number=number))

        assert response.status_code == 302
        assert response["Location"].startswith("/accounts/login/")

    @pytest.mark.parametrize("url", STAFF_PAGES)
    def test_customers_get_403(self, url: str, number: str) -> None:
        assert _client(R.CUSTOMER).get(url.format(number=number)).status_code == 403

    @pytest.mark.parametrize("role", [R.STAFF, R.ADMIN])
    @pytest.mark.parametrize("url", STAFF_PAGES)
    def test_staff_and_admin_open_them(self, url: str, role: str, number: str) -> None:
        assert _client(role).get(url.format(number=number)).status_code == 200

    def test_customers_cant_post_actions(self) -> None:
        order = f.OrderFactory.create(status="paid")

        assert _client(R.CUSTOMER).post(f"/staff/orders/{order.number}/pack/").status_code == 403
        order.refresh_from_db()
        assert order.status == "paid"

    def test_staff_link_in_the_header_only_for_staff(self) -> None:
        assert 'href="/staff/orders/"' in _client(R.STAFF).get("/").content.decode()
        assert 'href="/staff/orders/"' not in _client(R.CUSTOMER).get("/").content.decode()

    def test_home_redirects_to_the_orders(self) -> None:
        response = _client(R.STAFF).get("/staff/")

        assert response.status_code == 302
        assert response["Location"] == "/staff/orders/"
