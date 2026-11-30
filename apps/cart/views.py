"""Thin views: parse input → call service/selector → render.

CRT-5: add, update and remove answer HTMX requests (`HX-Request: true`) with a fragment that
replaces part of the page. Without JavaScript the same forms post normally and get a redirect,
so the cart works either way.
"""

from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from apps.cart.services import CartError, CartService


def _is_htmx(request: HttpRequest) -> bool:
    return request.headers.get("HX-Request") == "true"


def _quantity(request: HttpRequest, default: str | None = None) -> int:
    """The posted quantity. Raises ValueError for a missing or non-numeric value."""
    raw = request.POST.get("quantity", default)
    if raw is None:
        raise ValueError("quantity missing")
    return int(raw)


def _cart_fragment(request: HttpRequest, error: str = "") -> HttpResponse:
    cart = CartService.for_request(request).view()
    return render(request, "cart/_cart.html", {"cart": cart, "error": error})


def cart_detail(request: HttpRequest) -> HttpResponse:
    cart = CartService.for_request(request).view()
    return render(request, "cart/cart.html", {"cart": cart, "error": ""})


@require_POST
def cart_add(request: HttpRequest) -> HttpResponse:
    error = ""
    try:
        variant_id = int(request.POST["variant_id"])
        CartService.for_request(request).add(
            variant_id=variant_id, quantity=_quantity(request, default="1")
        )
    except (KeyError, ValueError):
        error = "Invalid request."
    except CartError as exc:
        error = str(exc)
    if _is_htmx(request):
        # The product page swaps this into the status line next to the button.
        return render(request, "cart/_added.html", {"error": error})
    if error:
        messages.error(request, error)
    else:
        messages.success(request, "Added to cart.")
    return redirect("cart:detail")


@require_POST
def cart_update(request: HttpRequest, variant_id: int) -> HttpResponse:
    error = ""
    try:
        CartService.for_request(request).update(variant_id=variant_id, quantity=_quantity(request))
    except ValueError:
        error = "Enter a whole number."
    except CartError as exc:
        error = str(exc)
    if _is_htmx(request):
        return _cart_fragment(request, error)
    if error:
        messages.error(request, error)
    return redirect("cart:detail")


@require_POST
def cart_remove(request: HttpRequest, variant_id: int) -> HttpResponse:
    CartService.for_request(request).remove(variant_id=variant_id)
    if _is_htmx(request):
        return _cart_fragment(request)
    return redirect("cart:detail")
