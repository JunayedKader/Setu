"""Phase 8: design system applied everywhere; HTMX filters; loading, empty and error states."""

import re
from pathlib import Path

import pytest
from django.conf import settings
from django.template.loader import render_to_string
from django.test import Client

from apps.cart.services import CartWarning, WarningKind
from tests import factories as f

TEMPLATES = Path(settings.BASE_DIR) / "templates"
HTML = sorted(TEMPLATES.rglob("*.html"))
HTMX = {"HX-Request": "true"}


def _rel(path: Path) -> str:
    return path.relative_to(TEMPLATES).as_posix()


class TestTemplatesUseTheComponents:
    """A guard so pages can't drift back to unstyled markup."""

    @pytest.mark.parametrize("path", HTML, ids=_rel)
    def test_no_django_default_form_layouts(self, path: Path) -> None:
        assert not re.search(r"\.as_(p|table|ul)\b", path.read_text(encoding="utf-8"))

    @pytest.mark.parametrize("path", HTML, ids=_rel)
    def test_no_inline_styles_or_scripts(self, path: Path) -> None:
        # Inline style attributes and on* handlers would be blocked by the Phase 11 CSP.
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"\sstyle=", text)
        assert not re.search(r"\son[a-z]+=", text)
        assert "<script>" not in text

    @pytest.mark.parametrize(
        "path",
        [
            p
            for p in HTML
            if not p.name.startswith("_")
            and p.parent.name != "components"
            and p.name not in {"base.html", "500.html"}
        ],
        ids=_rel,
    )
    def test_every_page_extends_the_base_layout(self, path: Path) -> None:
        assert path.read_text(encoding="utf-8").startswith('{% extends "base.html" %}')


@pytest.mark.django_db
class TestProductListHtmx:
    def test_full_page_without_htmx(self, client: Client) -> None:
        response = client.get("/?q=shirt")
        body = response.content.decode()
        assert "<html" in body
        assert 'id="results"' in body
        assert "HX-Request" in response["Vary"]

    def test_htmx_request_gets_only_the_results(self, client: Client) -> None:
        f.VariantFactory.create(product__name="Blue Shirt", product__slug="blue-shirt")
        response = client.get("/?q=shirt", headers=HTMX)
        body = response.content.decode()
        assert "<html" not in body
        assert "Blue Shirt" in body
        assert "data-result-count" in body
        assert "HX-Request" in response["Vary"]

    def test_history_restore_gets_the_full_page(self, client: Client) -> None:
        headers = {**HTMX, "HX-History-Restore-Request": "true"}
        assert "<html" in client.get("/?q=shirt", headers=headers).content.decode()

    def test_filter_form_targets_the_results(self, client: Client) -> None:
        body = client.get("/").content.decode()
        assert 'hx-target="#results"' in body
        assert 'hx-push-url="true"' in body

    def test_filtered_with_no_match_offers_to_clear(self, client: Client) -> None:
        f.VariantFactory.create(product__name="Blue Shirt")
        body = client.get("/?q=kettle", headers=HTMX).content.decode()
        assert "Nothing matches these filters" in body
        assert "Show all products" in body

    def test_empty_catalogue_says_so(self, client: Client) -> None:
        body = client.get("/").content.decode()
        assert "No products here yet" in body
        assert "make seed" not in body  # no developer hints for customers

    def test_sorting_alone_is_not_a_filter(self, client: Client) -> None:
        body = client.get("/?sort=price_asc").content.decode()
        assert "No products here yet" in body
        assert "Clear filters" not in body


@pytest.mark.django_db
class TestProductPage:
    @pytest.mark.parametrize(("stock", "maximum"), [(3, 3), (10, 10), (25, 10)])
    def test_quantity_max_is_stock_capped_at_10(
        self, client: Client, stock: int, maximum: int
    ) -> None:
        f.VariantFactory.create(product__slug="tee", stock=stock)
        body = client.get("/products/tee/").content.decode()
        assert f'max="{maximum}"' in body

    def test_add_to_cart_disables_its_button_while_sending(self, client: Client) -> None:
        f.VariantFactory.create(product__slug="tee")
        assert 'hx-disabled-elt="find button"' in client.get("/products/tee/").content.decode()


class TestCartWarningNames:
    def test_names_the_variant(self) -> None:
        w = CartWarning(WarningKind.OUT_OF_STOCK, "Blue Shirt", variant_label="Size: M")
        assert w.text == "Blue Shirt (Size: M) is out of stock and was removed from your cart."

    def test_product_without_options_is_named_alone(self) -> None:
        w = CartWarning(WarningKind.OUT_OF_STOCK, "Kettle")
        assert w.text == "Kettle is out of stock and was removed from your cart."

    @pytest.mark.django_db
    def test_cart_line_shows_the_variant(self, client: Client) -> None:
        variant = f.VariantFactory.create(attributes={"size": "L"}, stock=5)
        client.post("/cart/add/", {"variant_id": variant.pk, "quantity": 1})
        assert "Size: L" in client.get("/cart/").content.decode()


@pytest.mark.django_db
class TestErrorPages:
    def test_404_uses_the_shop_layout(self, client: Client) -> None:
        response = client.get("/products/no-such-thing/")
        assert response.status_code == 404
        body = response.content.decode()
        assert "We couldn't find that page" in body
        assert "css/components.css" in body

    def test_500_renders_without_any_context(self) -> None:
        html = render_to_string("500.html")
        assert "Something went wrong on our side" in html
        assert "css/components.css" in html

    def test_csrf_failure_page(self) -> None:
        response = Client(enforce_csrf_checks=True).post("/cart/add/", {"variant_id": 1})
        assert response.status_code == 403
        assert "That form has expired" in response.content.decode()


@pytest.mark.django_db
class TestStates:
    def test_empty_cart_offers_the_shop(self, client: Client) -> None:
        body = client.get("/cart/").content.decode()
        assert "data-empty-state" in body
        assert "Browse products" in body

    def test_order_list_shows_status_badges(self, client: Client) -> None:
        customer = f.UserFactory.create()
        f.OrderFactory.create(user=customer, status="shipped")
        client.force_login(customer)
        body = client.get("/orders/").content.decode()
        assert 'class="badge badge--info" data-status="shipped">Shipped</span>' in body

    def test_htmx_error_region_is_on_every_page(self, client: Client) -> None:
        body = client.get("/cart/").content.decode()
        assert 'id="htmx-error"' in body
        assert "js/setu.js" in body
