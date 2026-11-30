"""Walk the multi-step checkout (ORD-1) through the real endpoints."""

from typing import TYPE_CHECKING

from django.test import Client

if TYPE_CHECKING:  # the test client's response type exists only in django-stubs
    from django.test.client import _MonkeyPatchedWSGIResponse

ADDRESS = {
    "name": "Rahim Uddin",
    "phone": "01711000000",
    "address_line": "House 1, Road 2",
    "area": "Dhanmondi",
    "district": "Dhaka",
}
GUEST = {"email": "guest@example.com", **ADDRESS}


def fill_steps(
    client: Client,
    *,
    address: dict[str, str] | None = None,
    zone: str = "dhaka",
    payment_method: str = "online",
) -> None:
    """Answer the address, shipping and payment steps; stop before placing the order.

    `address` defaults to the guest form; pass {"saved": "<id>"} or {"saved": "new", ...} for a
    customer.
    """
    steps = [
        ("/checkout/address/", GUEST if address is None else address, "/checkout/shipping/"),
        ("/checkout/shipping/", {"zone": zone}, "/checkout/payment/"),
        ("/checkout/payment/", {"payment_method": payment_method}, "/checkout/review/"),
    ]
    for url, data, next_url in steps:
        response = client.post(url, data)
        assert response.status_code == 302, f"{url} did not accept {data}"
        assert response["Location"] == next_url, f"{url} sent us to {response['Location']}"


def place(
    client: Client,
    *,
    address: dict[str, str] | None = None,
    zone: str = "dhaka",
    payment_method: str = "online",
) -> "_MonkeyPatchedWSGIResponse":
    """Fill every step and place the order; returns the review POST's response."""
    fill_steps(client, address=address, zone=zone, payment_method=payment_method)
    return client.post("/checkout/review/")
