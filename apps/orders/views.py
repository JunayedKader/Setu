"""Thin views: parse input → call service/selector → render.

Checkout (ORD-1) is four steps: address → shipping → payment → review (place order). Answers
live in the session under "checkout" until the order is placed. Every step first runs the cart
check (CRT-4: any change sends the customer back to the cart) and ACC-2, and a step whose
earlier steps aren't done redirects to the first missing one.
"""

from dataclasses import dataclass
from typing import Any, cast

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_POST

from apps.accounts import selectors as accounts_selectors
from apps.cart import services as cart_services
from apps.orders import links, selectors, services
from apps.orders.forms import (
    NEW_ADDRESS,
    CustomerAddressForm,
    GuestAddressForm,
    PaymentForm,
    ShippingForm,
)
from apps.orders.models import Order
from apps.payments import services as payment_services
from config import ratelimit

UNVERIFIED_MESSAGE = "Please verify your email address before placing an order."
STATE_KEY = "checkout"
PLACED_KEY = "placed_orders"  # order numbers this session may see on the "placed" page

ZONE_LABELS: dict[str, str] = {"dhaka": "Inside Dhaka", "outside": "Outside Dhaka"}
PAYMENT_LABELS: dict[str, str] = {
    Order.PaymentMethod.ONLINE: "Pay online now",
    Order.PaymentMethod.COD: "Cash on delivery",
}

# (session key filled by the step, step URL name), in step order.
_STEPS = (
    ("address", "orders:address"),
    ("zone", "orders:shipping"),
    ("payment_method", "orders:payment"),
)


@dataclass
class _Checkout:
    cart_service: cart_services.CartService
    cart: cart_services.CartView
    user_id: int | None
    state: dict[str, Any]

    @property
    def zone(self) -> services.Zone:
        return cast(services.Zone, self.state["zone"])

    def quote(self, zone: services.Zone | None = None) -> services.Quote:
        return services.quote(subtotal_paisa=self.cart.subtotal_paisa, zone=zone or self.zone)


def _start(request: HttpRequest, step: int) -> _Checkout | HttpResponse:
    """Common checks for step `step` (0 = address … 3 = review). A response means: go there."""
    cart_service = cart_services.CartService.for_request(request)
    cart = cart_service.view()
    if cart.warnings:
        # CRT-4: the cart changed since the customer last saw it (price, stock, availability).
        # Show what changed on the cart page before anything is ordered.
        for warning in cart.warnings:
            messages.warning(request, warning.text)
        return redirect("cart:detail")
    if not cart.lines:
        messages.info(request, "Your cart is empty.")
        return redirect("cart:detail")
    user_id: int | None = request.user.pk if request.user.is_authenticated else None
    # ACC-2: stop unverified customers before they fill in anything. place_order enforces the
    # same rule, so no other code path can skip it.
    if user_id is not None and not accounts_selectors.can_place_order(user_id):
        messages.error(request, UNVERIFIED_MESSAGE)
        return redirect("accounts:account")
    state = dict(request.session.get(STATE_KEY, {}))
    for key, url in _STEPS[:step]:
        if key not in state:
            return redirect(url)
    return _Checkout(cart_service=cart_service, cart=cart, user_id=user_id, state=state)


def _save(request: HttpRequest, state: dict[str, Any]) -> None:
    request.session[STATE_KEY] = state


def _render(request: HttpRequest, template: str, co: _Checkout, **context: Any) -> HttpResponse:
    return render(
        request,
        template,
        {"lines": co.cart.lines, "subtotal_paisa": co.cart.subtotal_paisa, **context},
    )


def checkout(request: HttpRequest) -> HttpResponse:
    """Entry point: continue at the first unfinished step."""
    co = _start(request, len(_STEPS))
    if isinstance(co, HttpResponse):
        return co
    return redirect("orders:review")


@require_http_methods(["GET", "POST"])
def address(request: HttpRequest) -> HttpResponse:
    co = _start(request, 0)
    if isinstance(co, HttpResponse):
        return co
    data = request.POST if request.method == "POST" else None
    if co.user_id is None:
        initial = {**co.state.get("address", {}), **co.state.get("contact", {})}
        guest = GuestAddressForm(data, initial=initial)
        if guest.is_valid():
            snapshot = guest.address()
            contact = {"email": guest.cleaned_data["email"], "phone": snapshot["phone"]}
            return _address_done(request, co, snapshot, contact, saved=None)
        return _render(request, "orders/address.html", co, form=guest)

    book = list(accounts_selectors.addresses_for(co.user_id))
    initial = dict(co.state.get("address", {}))
    if "saved" in co.state:
        initial["saved"] = co.state["saved"]
    form = CustomerAddressForm(data, initial=initial, saved=[(a.pk, str(a)) for a in book])
    if form.is_valid():
        email = getattr(request.user, "email", "")
        choice = form.cleaned_data["saved"]
        if choice == NEW_ADDRESS:
            snapshot = form.address()
        else:
            chosen = next(a for a in book if str(a.pk) == choice)
            snapshot = {
                "name": chosen.name,
                "phone": chosen.phone,
                "address_line": chosen.address_line,
                "area": chosen.area,
                "district": chosen.district,
            }
        contact = {"email": email, "phone": snapshot["phone"]}
        return _address_done(request, co, snapshot, contact, saved=choice)
    return _render(request, "orders/address.html", co, form=form)


def _address_done(
    request: HttpRequest,
    co: _Checkout,
    snapshot: dict[str, str],
    contact: dict[str, str],
    *,
    saved: str | None,
) -> HttpResponse:
    # The address is stored as a snapshot: editing the address book later doesn't change it.
    co.state.update(address=snapshot, contact=contact)
    if saved is not None:
        co.state["saved"] = saved
    _save(request, co.state)
    return redirect("orders:shipping")


@require_http_methods(["GET", "POST"])
def shipping(request: HttpRequest) -> HttpResponse:
    co = _start(request, 1)
    if isinstance(co, HttpResponse):
        return co
    options = [
        (zone, label, co.quote(cast(services.Zone, zone)).shipping_paisa)
        for zone, label in ZONE_LABELS.items()
    ]
    form = ShippingForm(
        request.POST if request.method == "POST" else None,
        initial={"zone": co.state.get("zone")},
        choices=[(zone, label) for zone, label, _ in options],
    )
    if form.is_valid():
        co.state["zone"] = form.cleaned_data["zone"]
        _save(request, co.state)
        return redirect("orders:payment")
    return _render(
        request,
        "orders/shipping.html",
        co,
        form=form,
        options=options,
        selected=form["zone"].value(),
        free_from_paisa=services.FREE_SHIPPING_FROM_PAISA,
    )


def _payment_choices(price: services.Quote) -> list[tuple[str, str]]:
    methods = [Order.PaymentMethod.ONLINE]
    if price.cod_available:  # PAY-10: above ৳10,000 only online payment is offered
        methods.append(Order.PaymentMethod.COD)
    return [(str(m), PAYMENT_LABELS[m]) for m in methods]


@require_http_methods(["GET", "POST"])
def payment(request: HttpRequest) -> HttpResponse:
    co = _start(request, 2)
    if isinstance(co, HttpResponse):
        return co
    price = co.quote()
    choices = _payment_choices(price)
    form = PaymentForm(
        request.POST if request.method == "POST" else None,
        initial={"payment_method": co.state.get("payment_method")},
        choices=choices,
    )
    if form.is_valid():
        co.state["payment_method"] = form.cleaned_data["payment_method"]
        _save(request, co.state)
        return redirect("orders:review")
    return _render(
        request,
        "orders/payment.html",
        co,
        form=form,
        options=choices,
        selected=form["payment_method"].value(),
        quote=price,
        cod_max_paisa=services.COD_MAX_TOTAL_PAISA,
    )


def _cod_no_longer_available(request: HttpRequest, co: _Checkout) -> HttpResponse:
    co.state.pop("payment_method", None)
    _save(request, co.state)
    messages.error(
        request,
        "Cash on delivery is only available for orders up to ৳10,000. "
        "Please choose another payment method.",
    )
    return redirect("orders:payment")


@require_http_methods(["GET", "POST"])
@ratelimit.checkout_limited  # SPEC §4: 5 orders per 10 min per session/account, 30 per IP
def review(request: HttpRequest) -> HttpResponse:
    co = _start(request, 3)
    if isinstance(co, HttpResponse):
        return co
    price = co.quote()
    method = co.state["payment_method"]
    is_cod = method == Order.PaymentMethod.COD
    if is_cod and not price.cod_available:
        # The cart or the zone changed after the payment step and the total passed the limit.
        return _cod_no_longer_available(request, co)

    if request.method == "POST":
        lines = co.cart.lines
        contact = co.state["contact"]
        try:
            # Order and payment are created together or not at all: if starting the payment
            # fails, the order and its stock reservation roll back and the cart is kept.
            with transaction.atomic():
                order = services.place_order(
                    lines=[(line.variant_id, line.quantity) for line in lines],
                    contact=services.Contact(email=contact["email"], phone=contact["phone"]),
                    shipping_address=co.state["address"],
                    zone=co.zone,
                    payment_method=method,
                    user_id=co.user_id,
                )
                if is_cod:
                    payment_services.record_cod_payment(order_id=order.pk)
                    payment_url = None
                else:
                    payment_url = payment_services.start_payment(order_id=order.pk)
        except payment_services.PaymentUnavailable:
            # Rolled back: no order, no reservation, the cart is kept. Nothing was charged.
            messages.error(
                request,
                "We couldn't reach the payment provider, so your order wasn't placed."
                " Please try again in a moment.",
            )
            return redirect("orders:review")
        except services.EmailNotVerified:
            messages.error(request, UNVERIFIED_MESSAGE)
            return redirect("accounts:account")
        except services.CodNotAvailable:
            return _cod_no_longer_available(request, co)
        except services.LinesUnavailable as exc:
            # ORD-3: stock or availability changed between the cart check above and the
            # reservation (another customer was faster). Name the lines; the cart page then
            # shows exactly what changed.
            failed = [
                f"{line.product_name} ({line.sku})"
                for line in lines
                if line.variant_id in exc.variant_ids
            ]
            messages.error(
                request,
                f"Some items just sold out or became unavailable: {', '.join(failed)}."
                " Please review your cart.",
            )
            return redirect("cart:detail")
        co.cart_service.clear()
        request.session.pop(STATE_KEY, None)
        if payment_url is not None:
            return redirect(payment_url)
        request.session[PLACED_KEY] = [*request.session.get(PLACED_KEY, [])[-9:], order.number]
        return redirect("orders:placed", number=order.number)

    return _render(
        request,
        "orders/review.html",
        co,
        address=co.state["address"],
        contact=co.state["contact"],
        zone_label=ZONE_LABELS[co.zone],
        payment_label=PAYMENT_LABELS[method],
        quote=price,
        is_cod=is_cod,
    )


def placed(request: HttpRequest, number: str) -> HttpResponse:
    """Confirmation page for a COD order, shown only to the session that placed it."""
    if number not in request.session.get(PLACED_KEY, []):
        raise Http404
    order = selectors.order_summary_by_number(number)
    if order is None:
        raise Http404
    return render(request, "orders/placed.html", {"order": order})


# ---------------------------------------------------------------------------- order pages
# ORD-7: customers see their orders; ORD-8: customers and guests (through the signed link in
# their order emails) cancel while the order awaits payment or confirmation. Order numbers are
# guessable, so a page is shown only to the order's owner or to whoever holds its link.
ORDERS_PER_PAGE = 20
CANCEL_REASON = "cancelled by the customer"
NOT_CANCELLABLE = "This order can no longer be cancelled. Please contact us if you need help."


def _own_order(request: HttpRequest, number: str) -> Order:
    order = selectors.order_page(number)
    if order is None or order.user_id != request.user.pk:
        raise Http404  # not "403": don't confirm that someone else's order exists
    return order


def _linked_order(token: str) -> Order:
    number = links.number_from_token(token)
    order = selectors.order_page(number) if number else None
    if order is None:
        raise Http404
    return order


def _detail(
    request: HttpRequest, order: Order, *, cancel_url: str, reorder_url: str | None
) -> HttpResponse:
    return render(
        request,
        "orders/detail.html",
        {
            "order": order,
            "items": order.items.all(),
            "events": order.status_events.all(),
            "can_cancel": order.status in services.CUSTOMER_CANCELLABLE,
            "cancel_url": cancel_url,
            "reorder_url": reorder_url,
        },
    )


def _cancel(request: HttpRequest, order: Order, *, actor: str) -> None:
    try:
        payment_services.cancel_order(
            order_id=order.pk, actor=actor, reason=CANCEL_REASON, by="customer"
        )
    except services.InvalidTransition:
        messages.error(request, NOT_CANCELLABLE)
    else:
        messages.success(request, f"Order {order.number} is cancelled.")


@login_required
def order_list(request: HttpRequest) -> HttpResponse:
    user_id = cast(int, request.user.pk)  # @login_required: a real, saved user
    page = Paginator(selectors.customer_orders(user_id), ORDERS_PER_PAGE).get_page(
        request.GET.get("page")
    )
    return render(request, "orders/list.html", {"page": page})


@login_required
def order_detail(request: HttpRequest, number: str) -> HttpResponse:
    order = _own_order(request, number)
    return _detail(
        request,
        order,
        cancel_url=reverse("order_pages:cancel", args=[number]),
        reorder_url=reverse("order_pages:reorder", args=[number]),
    )


@login_required
@require_POST
def order_cancel(request: HttpRequest, number: str) -> HttpResponse:
    order = _own_order(request, number)
    _cancel(request, order, actor="customer")
    return redirect("order_pages:detail", number=number)


@login_required
@require_POST
def reorder(request: HttpRequest, number: str) -> HttpResponse:
    """ORD-7: copy the order's lines into the cart at current prices and stock."""
    order = _own_order(request, number)
    cart = cart_services.CartService.for_request(request)
    warnings = cart.add_lines(selectors.reorder_lines(order.pk))
    messages.success(request, f"Added the items from order {number} to your cart.")
    for warning in warnings:
        messages.warning(request, warning.text)
    return redirect("cart:detail")


def linked_order(request: HttpRequest, token: str) -> HttpResponse:
    """The order page behind the link in order emails (guests have no account)."""
    order = _linked_order(token)
    return _detail(
        request,
        order,
        cancel_url=reverse("order_pages:link_cancel", args=[token]),
        reorder_url=None,
    )


@require_POST
def linked_order_cancel(request: HttpRequest, token: str) -> HttpResponse:
    order = _linked_order(token)
    _cancel(request, order, actor="customer" if order.user_id else "guest")
    return redirect("order_pages:link", token=token)
