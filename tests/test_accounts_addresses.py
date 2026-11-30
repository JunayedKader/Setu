"""ACC-5: address book — several addresses, exactly one default, BD phone format."""

import pytest
from django.core.exceptions import ValidationError
from django.test import Client

from apps.accounts import selectors, services
from apps.accounts.models import Address, User
from tests import factories as f

pytestmark = pytest.mark.django_db

DATA = services.AddressData(
    name="Rahim Uddin",
    phone="01711000000",
    address_line="House 1, Road 2",
    area="Dhanmondi",
    district="Dhaka",
)
FORM = {
    "name": "Rahim Uddin",
    "phone": "01711000000",
    "address_line": "House 1, Road 2",
    "area": "Dhanmondi",
    "district": "Dhaka",
}


def _defaults(user: User) -> list[int]:
    return list(Address.objects.filter(user=user, is_default=True).values_list("pk", flat=True))


class TestServices:
    def test_first_address_becomes_the_default(self) -> None:
        user = f.UserFactory.create()
        first = services.add_address(user_id=user.pk, data=DATA)
        second = services.add_address(user_id=user.pk, data=DATA)
        assert _defaults(user) == [first.pk]
        assert not second.is_default

    def test_make_default_moves_the_default(self) -> None:
        user = f.UserFactory.create()
        services.add_address(user_id=user.pk, data=DATA)
        second = services.add_address(user_id=user.pk, data=DATA, make_default=True)
        assert _defaults(user) == [second.pk]

    def test_set_default(self) -> None:
        user = f.UserFactory.create()
        first = services.add_address(user_id=user.pk, data=DATA)
        second = services.add_address(user_id=user.pk, data=DATA)
        services.set_default_address(user_id=user.pk, address_id=second.pk)
        assert _defaults(user) == [second.pk]
        services.set_default_address(user_id=user.pk, address_id=first.pk)
        assert _defaults(user) == [first.pk]

    def test_deleting_the_default_promotes_the_newest_remaining(self) -> None:
        user = f.UserFactory.create()
        first = services.add_address(user_id=user.pk, data=DATA)
        services.add_address(user_id=user.pk, data=DATA)
        newest = services.add_address(user_id=user.pk, data=DATA)
        services.delete_address(user_id=user.pk, address_id=first.pk)
        assert _defaults(user) == [newest.pk]

    def test_deleting_a_non_default_keeps_the_default(self) -> None:
        user = f.UserFactory.create()
        first = services.add_address(user_id=user.pk, data=DATA)
        second = services.add_address(user_id=user.pk, data=DATA)
        services.delete_address(user_id=user.pk, address_id=second.pk)
        assert _defaults(user) == [first.pk]

    def test_deleting_the_last_address_leaves_an_empty_book(self) -> None:
        user = f.UserFactory.create()
        only = services.add_address(user_id=user.pk, data=DATA)
        services.delete_address(user_id=user.pk, address_id=only.pk)
        assert not Address.objects.filter(user=user).exists()

    def test_update_and_make_default_together(self) -> None:
        user = f.UserFactory.create()
        services.add_address(user_id=user.pk, data=DATA)
        second = services.add_address(user_id=user.pk, data=DATA)
        changed = services.AddressData(**{**vars(DATA), "area": "Banani"})
        services.update_address(
            user_id=user.pk, address_id=second.pk, data=changed, make_default=True
        )
        second.refresh_from_db()
        assert second.area == "Banani"
        assert _defaults(user) == [second.pk]

    def test_update(self) -> None:
        user = f.UserFactory.create()
        address = services.add_address(user_id=user.pk, data=DATA)
        changed = services.AddressData(**{**vars(DATA), "area": "Gulshan"})
        services.update_address(user_id=user.pk, address_id=address.pk, data=changed)
        address.refresh_from_db()
        assert address.area == "Gulshan"
        assert address.is_default

    @pytest.mark.parametrize(
        "phone", ["0171100000", "017110000000", "02711000000", "+8801711000000"]
    )
    def test_phone_must_be_bd_format(self, phone: str) -> None:
        user = f.UserFactory.create()
        with pytest.raises(ValidationError):
            services.add_address(user_id=user.pk, data=services.AddressData(
                **{**vars(DATA), "phone": phone}
            ))  # fmt: skip
        assert not Address.objects.exists()

    def test_cannot_touch_another_users_address(self) -> None:
        owner, other = f.UserFactory.create(), f.UserFactory.create()
        address = services.add_address(user_id=owner.pk, data=DATA)
        with pytest.raises(services.AddressNotFound):
            services.delete_address(user_id=other.pk, address_id=address.pk)
        with pytest.raises(services.AddressNotFound):
            services.set_default_address(user_id=other.pk, address_id=address.pk)
        with pytest.raises(services.AddressNotFound):
            services.update_address(user_id=other.pk, address_id=address.pk, data=DATA)
        assert Address.objects.filter(pk=address.pk).exists()


class TestViews:
    def test_pages_require_login(self, client: Client) -> None:
        for url in ("/accounts/addresses/", "/accounts/addresses/new/"):
            assert client.get(url)["Location"].startswith("/accounts/login/")

    def test_add_list_edit_delete(self, client: Client) -> None:
        user = f.UserFactory.create()
        client.force_login(user)
        assert client.post("/accounts/addresses/new/", FORM).status_code == 302
        address = Address.objects.get(user=user)
        assert address.is_default
        assert "Dhanmondi" in client.get("/accounts/addresses/").content.decode()

        edit_url = f"/accounts/addresses/{address.pk}/edit/"
        assert "Rahim Uddin" in client.get(edit_url).content.decode()  # pre-filled
        client.post(edit_url, {**FORM, "area": "Gulshan"})
        address.refresh_from_db()
        assert address.area == "Gulshan"

        client.post(f"/accounts/addresses/{address.pk}/delete/")
        assert not Address.objects.filter(user=user).exists()

    def test_make_default_from_the_form_and_the_button(self, client: Client) -> None:
        user = f.UserFactory.create()
        client.force_login(user)
        client.post("/accounts/addresses/new/", FORM)
        client.post("/accounts/addresses/new/", {**FORM, "make_default": "on"})
        first, second = Address.objects.filter(user=user).order_by("pk")
        assert _defaults(user) == [second.pk]
        client.post(f"/accounts/addresses/{first.pk}/default/")
        assert _defaults(user) == [first.pk]

    def test_bad_phone_shows_an_error(self, client: Client) -> None:
        client.force_login(f.UserFactory.create())
        response = client.post("/accounts/addresses/new/", {**FORM, "phone": "12345"})
        assert response.status_code == 200
        assert "01XXXXXXXXX" in response.content.decode()
        assert not Address.objects.exists()

    def test_another_users_address_is_404(self, client: Client) -> None:
        address = f.AddressFactory.create(is_default=True)
        client.force_login(f.UserFactory.create())
        assert client.get(f"/accounts/addresses/{address.pk}/edit/").status_code == 404
        assert client.post(f"/accounts/addresses/{address.pk}/edit/", FORM).status_code == 404
        assert client.post(f"/accounts/addresses/{address.pk}/delete/").status_code == 404
        assert client.post(f"/accounts/addresses/{address.pk}/default/").status_code == 404
        assert Address.objects.filter(pk=address.pk, is_default=True).exists()

    def test_delete_and_default_are_post_only(self, client: Client) -> None:
        user = f.UserFactory.create()
        address = f.AddressFactory.create(user=user)
        client.force_login(user)
        assert client.get(f"/accounts/addresses/{address.pk}/delete/").status_code == 405
        assert client.get(f"/accounts/addresses/{address.pk}/default/").status_code == 405


def test_list_shows_default_first() -> None:
    user = f.UserFactory.create()
    services.add_address(user_id=user.pk, data=DATA)
    second = services.add_address(user_id=user.pk, data=DATA)
    services.set_default_address(user_id=user.pk, address_id=second.pk)
    assert selectors.addresses_for(user.pk)[0].pk == second.pk
