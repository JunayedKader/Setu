"""Walking skeleton (Phase 1 done-when): the full fake purchase through the real pages.

product → add to cart → checkout steps (stock reserved) → fake pay → server-side webhook → paid
(reservation committed).
"""

import pytest
from django.test import Client
from pytest_django import DjangoCaptureOnCommitCallbacks

from apps.inventory.models import StockReservation
from apps.orders import services as order_services
from apps.orders.models import Order
from apps.payments import services as payment_services
from apps.payments.models import Payment
from tests import factories as f
from tests.checkout_helpers import fill_steps, place

pytestmark = pytest.mark.django_db


def test_full_fake_purchase(
    client: Client, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
) -> None:
    variant = f.VariantFactory.create(price_paisa=125_000, stock=5, product__slug="phone")

    # Product page offers the variant.
    page = client.get("/products/phone/")
    assert page.status_code == 200
    assert "৳1,250" in page.content.decode()

    # Add to cart.
    response = client.post("/cart/add/", {"variant_id": variant.pk, "quantity": 2})
    assert response.status_code == 302
    assert "৳2,500" in client.get("/cart/").content.decode()

    # Checkout (address → shipping → payment → review): order created, stock reserved,
    # browser sent to the provider.
    response = place(client)
    assert response.status_code == 302
    order = Order.objects.get()
    payment = Payment.objects.get(order=order)
    assert response["Location"] == f"/payments/fake/pay/{payment.provider_txn_id}/"
    assert order.status == "pending_payment"
    assert order.total_paisa == 256_000  # 2 x ৳1,250 + ৳60 Dhaka shipping
    variant.refresh_from_db()
    assert variant.stock == 3
    assert StockReservation.objects.get(order=order).status == "active"

    # Customer clicks Pay. The webhook is delivered after commit by a Celery task (eager in
    # tests), server to server, not by the browser.
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(payment_page := response["Location"], {"outcome": "succeed"})
    assert response.status_code == 302
    assert payment_page != response["Location"]

    order.refresh_from_db()
    payment.refresh_from_db()
    assert order.status == "paid"
    assert payment.status == "succeeded"
    assert StockReservation.objects.get(order=order).status == "committed"
    variant.refresh_from_db()
    assert variant.stock == 3  # committed, not taken twice
    assert list(order.status_events.values_list("to_status", flat=True)) == [
        "pending_payment",
        "paid",
    ]

    # The return page now reports success.
    assert b"Payment confirmed" in client.get(response["Location"]).content


def test_checkout_fails_cleanly_when_stock_ran_out(client: Client) -> None:
    variant = f.VariantFactory.create(stock=2, sku="LAST-ONES", product__name="Lamp")
    client.post("/cart/add/", {"variant_id": variant.pk, "quantity": 2})
    fill_steps(client)
    # Someone else buys one between cart and checkout.
    type(variant).objects.filter(pk=variant.pk).update(stock=1)

    response = client.post("/checkout/review/", follow=True)

    # Back on the cart page, told why, with the line reduced to what's left (CRT-3/CRT-4).
    assert not Order.objects.exists()
    assert response.redirect_chain == [("/cart/", 302)]
    page = response.content.decode()
    assert "Only 1 of Lamp (Size: M) are available, so the quantity is now 1." in page
    assert "LAST-ONES" in page
    lines = response.context["cart"].lines
    assert [(line.variant_id, line.quantity) for line in lines] == [(variant.pk, 1)]


def test_checkout_reports_stock_lost_during_the_reservation(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The cart check passed, but another customer reserved the last units a moment later.
    variant = f.VariantFactory.create(stock=2, sku="RACED", product__name="Lamp")
    client.post("/cart/add/", {"variant_id": variant.pk, "quantity": 2})
    fill_steps(client)

    def sold_out(**kwargs: object) -> Order:
        raise order_services.LinesUnavailable([variant.pk])

    monkeypatch.setattr(order_services, "place_order", sold_out)

    response = client.post("/checkout/review/", follow=True)

    # ORD-3: the customer sees which lines failed, by name and SKU.
    assert not Order.objects.exists()
    assert response.redirect_chain == [("/cart/", 302)]
    page = response.content.decode()
    assert "Some items just sold out or became unavailable: Lamp (RACED)." in page
    assert response.context["cart"].lines  # the cart is kept


def test_payment_start_failure_rolls_back_the_order_and_keeps_the_cart(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    variant = f.VariantFactory.create(stock=5)
    client.post("/cart/add/", {"variant_id": variant.pk, "quantity": 2})

    def broken_start_payment(*, order_id: int) -> str:
        raise RuntimeError("provider down")

    monkeypatch.setattr(payment_services, "start_payment", broken_start_payment)

    with pytest.raises(RuntimeError):
        place(client)

    assert not Order.objects.exists()
    assert not StockReservation.objects.exists()
    variant.refresh_from_db()
    assert variant.stock == 5
    lines = client.get("/cart/").context["cart"].lines
    assert [(line.variant_id, line.quantity) for line in lines] == [(variant.pk, 2)]


def test_cannot_add_out_of_stock_variant(client: Client) -> None:
    variant = f.VariantFactory.create(stock=0)

    response = client.post("/cart/add/", {"variant_id": variant.pk}, follow=True)

    assert "out of stock" in response.content.decode()
    assert "cart" not in client.session


def test_inactive_product_is_404(client: Client) -> None:
    f.VariantFactory.create(product__slug="hidden", product__is_active=False)

    assert client.get("/products/hidden/").status_code == 404
