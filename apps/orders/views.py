"""Thin views: parse input → call service/selector → render."""

from django.contrib import messages
from django.db import transaction
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render

from apps.cart import services as cart_services
from apps.orders import services
from apps.orders.forms import CheckoutForm
from apps.payments import services as payment_services


def checkout(request: HttpRequest) -> HttpResponse:
    lines = cart_services.lines(request.session)
    if not lines:
        messages.info(request, "Your cart is empty.")
        return redirect("cart:detail")

    form = CheckoutForm(request.POST or None)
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
                    user_id=request.user.pk if request.user.is_authenticated else None,
                )
                payment_url = payment_services.start_payment(order_id=order.pk)
        except services.LinesUnavailable as exc:
            unavailable = {line.sku for line in lines if line.variant_id in exc.variant_ids}
            messages.error(request, f"Not enough stock for: {', '.join(sorted(unavailable))}.")
            return redirect("cart:detail")
        cart_services.clear(request.session)
        return redirect(payment_url)

    subtotal = sum(line.line_total_paisa for line in lines)
    return render(
        request, "orders/checkout.html", {"form": form, "lines": lines, "subtotal_paisa": subtotal}
    )
