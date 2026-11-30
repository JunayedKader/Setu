"""Walking skeleton (Phase 1 done-when): the full fake purchase through the real pages.

product → add to cart → checkout (stock reserved) → fake pay → server-side webhook → paid
(reservation committed).
"""

import pytest
from django.test import Client
from pytest_django import DjangoCaptureOnCommitCallbacks

from apps.inventory.models import StockReservation
from apps.orders.models import Order
from apps.payments import services as payment_services
from apps.payments.models import Payment
from tests import factories as f

pytestmark = pytest.mark.django_db

CHECKOUT = {
    "email": "guest@example.com",
    "phone": "01711000000",
    "name": "Rahim Uddin",
    "address_line": "House 1, Road 2",
    "area": "Dhanmondi",
    "district": "Dhaka",
    "zone": "dhaka",
}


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

    # Checkout: order created, stock reserved, browser sent to the provider.
    response = client.post("/checkout/", CHECKOUT)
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
    variant = f.VariantFactory.create(stock=2, sku="LAST-ONES")
    client.post("/cart/add/", {"variant_id": variant.pk, "quantity": 2})
    # Someone else buys them between cart and checkout.
    type(variant).objects.filter(pk=variant.pk).update(stock=1)

    response = client.post("/checkout/", CHECKOUT, follow=True)

    assert not Order.objects.exists()
    assert "LAST-ONES" in response.content.decode()


def test_payment_start_failure_rolls_back_the_order_and_keeps_the_cart(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    variant = f.VariantFactory.create(stock=5)
    client.post("/cart/add/", {"variant_id": variant.pk, "quantity": 2})

    def broken_start_payment(*, order_id: int) -> str:
        raise RuntimeError("provider down")

    monkeypatch.setattr(payment_services, "start_payment", broken_start_payment)

    with pytest.raises(RuntimeError):
        client.post("/checkout/", CHECKOUT)

    assert not Order.objects.exists()
    assert not StockReservation.objects.exists()
    variant.refresh_from_db()
    assert variant.stock == 5
    assert client.session["cart"] == {str(variant.pk): 2}


def test_cannot_add_out_of_stock_variant(client: Client) -> None:
    variant = f.VariantFactory.create(stock=0)

    response = client.post("/cart/add/", {"variant_id": variant.pk}, follow=True)

    assert "out of stock" in response.content.decode()
    assert "cart" not in client.session


def test_inactive_product_is_404(client: Client) -> None:
    f.VariantFactory.create(product__slug="hidden", product__is_active=False)

    assert client.get("/products/hidden/").status_code == 404
