"""Phase 8: `/styleguide` shows every component; open in DEBUG, staff-only otherwise."""

import pytest
from django.test import Client
from pytest_django import Settings

from apps.accounts.models import User
from apps.orders.models import Order
from apps.payments.models import Payment
from tests import factories as f

pytestmark = pytest.mark.django_db


class TestAccess:
    def test_anonymous_gets_404_when_debug_is_off(self, client: Client) -> None:
        assert client.get("/styleguide").status_code == 404

    def test_customer_gets_404_when_debug_is_off(self, client: Client) -> None:
        client.force_login(f.UserFactory.create())
        assert client.get("/styleguide").status_code == 404

    @pytest.mark.parametrize("role", [User.Role.STAFF, User.Role.ADMIN])
    def test_staff_and_admin_see_it(self, client: Client, role: str) -> None:
        client.force_login(f.UserFactory.create(role=role))
        assert client.get("/styleguide").status_code == 200

    def test_anyone_sees_it_in_debug(self, client: Client, settings: Settings) -> None:
        settings.DEBUG = True
        assert client.get("/styleguide").status_code == 200


class TestContent:
    @pytest.fixture
    def body(self, client: Client) -> str:
        client.force_login(f.UserFactory.create(role=User.Role.STAFF))
        return client.get("/styleguide").content.decode()

    def test_shows_every_component_section(self, body: str) -> None:
        for section in (
            "colour",
            "type",
            "space",
            "buttons",
            "forms",
            "cards",
            "alerts",
            "badges",
            "tables",
            "navigation",
            "shop",
            "states",
            "staff",
        ):
            assert f'id="{section}"' in body

    def test_every_order_and_payment_status_has_a_badge(self, body: str) -> None:
        for value, label in [*Order.Status.choices, *Payment.Status.choices]:
            assert f'data-status="{value}">{label}</span>' in body

    def test_shows_a_field_with_an_error(self, body: str) -> None:
        assert 'aria-invalid="true"' in body
        assert 'class="field__errors"' in body

    def test_loads_its_own_stylesheet(self, body: str) -> None:
        assert "css/styleguide.css" in body
