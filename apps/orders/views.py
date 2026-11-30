"""Thin views: parse input → call service/selector → render."""

from django.contrib import messages
from django.db import transaction
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render

from apps.accounts import selectors as accounts_selectors
from apps.cart import services as cart_services
from apps.orders import services
from apps.orders.forms import CheckoutForm
from apps.payments import services as payment_services

UNVERIFIED_MESSAGE = "Please verify your email address before placing an order."


def checkout(request: HttpRequest) -> HttpResponse:
    cart_service = cart_services.CartService.for_request(request)
    cart = cart_service.view()
    if cart.warnings:
        # CRT-4: the cart changed since the customer last saw it (price, stock, availability).
        # Show what changed on the cart page before anything is ordered.
        for warning in cart.warnings:
            messages.warning(request, warning.text)
        return redirect("cart:detail")
    lines = cart.lines
    if not lines:
        messages.info(request, "Your cart is empty.")
        return redirect("cart:detail")

    user_id: int | None = request.user.pk if request.user.is_authenticated else None
    # ACC-2: stop unverified customers before they fill in the form. place_order enforces the
    # same rule, so no other code path can skip it.
    if user_id is not None and not accounts_selectors.can_place_order(user_id):
        messages.error(request, UNVERIFIED_MESSAGE)
        return redirect("accounts:account")

    initial = accounts_selectors.checkout_defaults(user_id) if user_id is not None else {}
    form = CheckoutForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            # Order and payment are created together or not at all: if starting the payment
            # fails, the order and its stock reservation roll back and the cart is kept.
            with transaction.atomic():
                order = services.place_order(
                    lines=[(line.variant_id, line.quantity) for line in lines],
                    contact=services.Contact(email=data["email"], phone=data["phone"]),
                    shipping_address={
                        k: data[k] for k in ("name", "phone", "address_line", "area", "district")
                    },
                    zone=data["zone"],
                    user_id=user_id,
                )
                payment_url = payment_services.start_payment(order_id=order.pk)
        except services.EmailNotVerified:
            messages.error(request, UNVERIFIED_MESSAGE)
            return redirect("accounts:account")
        except services.LinesUnavailable as exc:
            # Stock or availability changed between the cart check above and the reservation
            # (another customer was faster). The cart page shows exactly what changed.
            unavailable = {line.sku for line in lines if line.variant_id in exc.variant_ids}
            messages.error(
                request,
                f"Some items just sold out or became unavailable: {', '.join(sorted(unavailable))}."
                " Please review your cart.",
            )
            return redirect("cart:detail")
        cart_service.clear()
        return redirect(payment_url)

    return render(
        request,
        "orders/checkout.html",
        {"form": form, "lines": lines, "subtotal_paisa": cart.subtotal_paisa},
    )
