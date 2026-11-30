"""Thin views: parse input → call service/selector → render."""

from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from apps.cart import services


def cart_detail(request: HttpRequest) -> HttpResponse:
    lines = services.lines(request.session)
    subtotal = sum(line.line_total_paisa for line in lines)
    return render(request, "cart/cart.html", {"lines": lines, "subtotal_paisa": subtotal})


@require_POST
def cart_add(request: HttpRequest) -> HttpResponse:
    try:
        variant_id = int(request.POST["variant_id"])
        quantity = int(request.POST.get("quantity", "1"))
        services.add(request.session, variant_id=variant_id, quantity=quantity)
    except (KeyError, ValueError):
        messages.error(request, "Invalid request.")
    except services.CartError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Added to cart.")
    return redirect("cart:detail")
