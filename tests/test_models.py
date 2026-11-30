"""Database constraints from the ERD (PLAN.md). These are the last line of defence when
application code is wrong, so they're tested directly against Postgres."""

from collections.abc import Callable
from typing import Any

import pytest
from django.db import IntegrityError, models
from django.db.models import ProtectedError

from apps.accounts.models import User
from tests import factories as f

pytestmark = pytest.mark.django_db


class TestFactories:
    @pytest.mark.parametrize(
        "factory",
        [
            f.UserFactory,
            f.AddressFactory,
            f.CategoryFactory,
            f.ProductFactory,
            f.ProductImageFactory,
            f.VariantFactory,
            f.CartFactory,
            f.CartItemFactory,
            f.OrderFactory,
            f.OrderItemFactory,
            f.OrderStatusEventFactory,
            f.StockReservationFactory,
            f.StockAdjustmentFactory,
            f.PaymentFactory,
            f.PaymentEventFactory,
        ],
    )
    def test_every_factory_creates_a_valid_row(self, factory: Any) -> None:
        obj = factory.create()
        obj.full_clean()
        assert obj.pk is not None


class TestUser:
    def test_email_is_the_login_and_is_lowercased(self) -> None:
        user = User.objects.create_user("Rahim@Example.COM", "pw-123456")

        assert user.email == "rahim@example.com"
        assert user.check_password("pw-123456")
        assert user.role == User.Role.CUSTOMER
        assert not user.is_staff

    def test_email_is_unique_case_insensitively(self) -> None:
        f.UserFactory.create(email="rahim@example.com")
        # Bypass the manager's lower-casing to prove the database itself enforces it.
        with pytest.raises(IntegrityError):
            User.objects.bulk_create([User(email="RAHIM@example.com")])

    def test_lookup_by_email_ignores_case(self) -> None:
        user = f.UserFactory.create(email="rahim@example.com")

        assert User.objects.get_by_natural_key("RAHIM@EXAMPLE.com") == user

    @pytest.mark.parametrize(
        ("role", "is_staff"),
        [(User.Role.CUSTOMER, False), (User.Role.STAFF, True), (User.Role.ADMIN, True)],
    )
    def test_is_staff_follows_role(self, role: str, is_staff: bool) -> None:
        assert f.UserFactory.create(role=role).is_staff is is_staff

    def test_superuser_is_admin(self) -> None:
        admin = User.objects.create_superuser("admin@example.com", "pw-123456")

        assert admin.role == User.Role.ADMIN
        assert admin.is_superuser and admin.is_staff


class TestAddress:
    def test_only_one_default_per_user(self) -> None:
        user = f.UserFactory.create()
        f.AddressFactory.create(user=user, is_default=True)
        f.AddressFactory.create(user=user, is_default=False)

        with pytest.raises(IntegrityError):
            f.AddressFactory.create(user=user, is_default=True)


class TestCatalog:
    def test_sku_is_unique(self) -> None:
        f.VariantFactory.create(sku="SKU-1")
        with pytest.raises(IntegrityError):
            f.VariantFactory.create(sku="SKU-1")

    def test_stock_cannot_go_negative(self) -> None:
        variant = f.VariantFactory.create(stock=1)
        with pytest.raises(IntegrityError):
            type(variant).objects.filter(pk=variant.pk).update(stock=models.F("stock") - 2)

    def test_category_cannot_be_its_own_parent(self) -> None:
        category = f.CategoryFactory.create()
        category.parent = category
        with pytest.raises(IntegrityError):
            category.save()

    def test_cart_quantity_limited_to_1_to_10(self) -> None:
        with pytest.raises(IntegrityError):
            f.CartItemFactory.create(quantity=11)


class TestOrders:
    def test_order_number_is_unique(self) -> None:
        f.OrderFactory.create(number="SETU-2026-000001")
        with pytest.raises(IntegrityError):
            f.OrderFactory.create(number="SETU-2026-000001")

    def test_total_must_equal_subtotal_plus_shipping(self) -> None:
        with pytest.raises(IntegrityError):
            f.OrderFactory.create(subtotal_paisa=100, shipping_paisa=50, total_paisa=100)


class TestPayments:
    def test_provider_txn_id_is_unique(self) -> None:
        f.PaymentFactory.create(provider_txn_id="txn-1")
        with pytest.raises(IntegrityError):
            f.PaymentFactory.create(provider_txn_id="txn-1")

    def test_verified_event_id_is_unique(self) -> None:
        f.PaymentEventFactory.create(provider_event_id="evt-1")
        with pytest.raises(IntegrityError):
            f.PaymentEventFactory.create(provider_event_id="evt-1")

    def test_rejected_events_do_not_block_the_genuine_one(self) -> None:
        # A forged webhook reusing an event ID must not stop the real event later.
        f.PaymentEventFactory.create(provider_event_id="evt-1", signature_valid=False, payment=None)
        f.PaymentEventFactory.create(provider_event_id="evt-1", signature_valid=False, payment=None)

        f.PaymentEventFactory.create(provider_event_id="evt-1", signature_valid=True)


# Each case: build the row that points at the order (or variant), then try deleting the target.
PROTECTED: list[tuple[str, Callable[[], Any], Callable[[Any], Any]]] = [
    ("order item -> order", lambda: f.OrderItemFactory.create(), lambda o: o.order),
    ("order item -> variant", lambda: f.OrderItemFactory.create(), lambda o: o.variant),
    ("status event -> order", lambda: f.OrderStatusEventFactory.create(), lambda o: o.order),
    ("reservation -> order", lambda: f.StockReservationFactory.create(), lambda o: o.order),
    ("reservation -> variant", lambda: f.StockReservationFactory.create(), lambda o: o.variant),
    ("adjustment -> variant", lambda: f.StockAdjustmentFactory.create(), lambda o: o.variant),
    ("payment -> order", lambda: f.PaymentFactory.create(), lambda o: o.order),
    ("payment event -> payment", lambda: f.PaymentEventFactory.create(), lambda o: o.payment),
    ("order -> user", lambda: f.OrderFactory.create(user=f.UserFactory.create()), lambda o: o.user),
]


@pytest.mark.parametrize(
    ("make", "target"), [(m, t) for _, m, t in PROTECTED], ids=[n for n, _, _ in PROTECTED]
)
def test_order_related_foreign_keys_are_protected(
    make: Callable[[], Any], target: Callable[[Any], Any]
) -> None:
    obj = make()
    with pytest.raises(ProtectedError):
        target(obj).delete()
