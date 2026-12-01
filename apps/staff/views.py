"""Staff pages under /staff/: fulfilment (ADM-2), packing slip, daily sales report (ADM-3).

Thin views: parse input → call a staff service/selector → render. Every POST is logged as a
StaffAction (ADM-4) by staff.services, in the same transaction as the change. Staff and Admin
both see these pages (SPEC §2: staff manage orders); customers get 403, visitors the login page.
"""

from collections.abc import Callable
from functools import wraps
from typing import Any

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils.cache import patch_vary_headers
from django.views.decorators.http import require_GET, require_POST

from apps.orders import selectors as orders_selectors
from apps.orders import services as orders_services
from apps.staff import selectors, services
from apps.staff.forms import (
    NoteForm,
    OrderFilterForm,
    ReasonForm,
    ResolveReviewForm,
    SalesReportForm,
)

ORDERS_PER_PAGE = 50

View = Callable[..., HttpResponse]


def staff_required(view: View) -> View:
    @wraps(view)
    def wrapper(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not request.user.is_staff:
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return wrapper


def _who(request: HttpRequest) -> services.Who:
    return services.Who(id=request.user.pk, email=getattr(request.user, "email", ""))


def _wants_results_only(request: HttpRequest) -> bool:
    return (
        request.headers.get("HX-Request") == "true"
        and request.headers.get("HX-History-Restore-Request") != "true"
    )


def _order_or_404(number: str) -> Any:
    order = orders_selectors.staff_order(number)
    if order is None:
        raise Http404("No such order")
    return order


@require_GET
@staff_required
def home(request: HttpRequest) -> HttpResponse:
    return redirect("staff:order_list")


@require_GET
@staff_required
def order_list(request: HttpRequest) -> HttpResponse:
    """Filter by status, payment, review flag; search by number/email/phone. HTMX swaps only
    `#results` (same pattern as the product list); without JavaScript it's a plain GET form."""
    form = OrderFilterForm(request.GET or None)
    filters = form.to_filters() if request.GET else orders_selectors.StaffOrderFilters()
    page = Paginator(orders_selectors.staff_orders(filters), ORDERS_PER_PAGE).get_page(
        request.GET.get("page")
    )
    context = {
        "form": form,
        "page": page,
        "orders": page.object_list,
        "is_filtered": any(v for k, v in request.GET.items() if k != "page"),
        "review_count": orders_selectors.review_count(),
    }
    template = (
        "staff/_order_results.html" if _wants_results_only(request) else "staff/order_list.html"
    )
    response = render(request, template, context)
    patch_vary_headers(response, ["HX-Request"])
    return response


def _detail(
    request: HttpRequest,
    order: Any,
    *,
    reason_forms: dict[str, ReasonForm] | None = None,
    note_form: NoteForm | None = None,
    resolve_form: ResolveReviewForm | None = None,
    status: int = 200,
) -> HttpResponse:
    reason_forms = reason_forms or {}
    window_open = selectors.return_window_open(order.pk)
    actions = [
        {
            "transition": t,
            "form": reason_forms.get(t.key)
            or (ReasonForm(prefix=t.key) if t.needs_reason else None),
        }
        for t in services.transitions_for(status=order.status, return_window_open=window_open)
    ]
    context = {
        "order": order,
        "items": order.items.all(),
        "events": order.status_events.all(),
        "notes": order.notes.all(),
        "actions": actions,
        "return_window_ends": selectors.return_window_ends(order.pk),
        "note_form": note_form or NoteForm(),
        "resolve_form": resolve_form or ResolveReviewForm(),
    }
    return render(request, "staff/order_detail.html", context, status=status)


@require_GET
@staff_required
def order_detail(request: HttpRequest, number: str) -> HttpResponse:
    return _detail(request, _order_or_404(number))


@require_POST
@staff_required
def order_action(request: HttpRequest, number: str, key: str) -> HttpResponse:
    """Move the order one step (ORD-5). The service decides whether it's allowed."""
    transition = services.TRANSITIONS.get(key)
    if transition is None:
        raise Http404("No such action")
    order = _order_or_404(number)
    reason = ""
    if transition.needs_reason:
        form = ReasonForm(request.POST, prefix=key)
        if not form.is_valid():
            return _detail(request, order, reason_forms={key: form}, status=400)
        reason = form.cleaned_data["reason"]
    try:
        services.perform(
            key=key, order_id=order.pk, order_number=order.number, who=_who(request), reason=reason
        )
    except orders_services.ReturnWindowClosed:
        messages.error(request, "Not refunded: the 7-day return window is over.")
    except orders_services.InvalidTransition:
        messages.error(
            request,
            f"“{transition.label}” isn't possible any more: the order changed. Nothing was done.",
        )
    except services.NothingToDo:
        messages.info(request, "Nothing to do: someone already did that.")
    else:
        messages.success(request, transition.done)
    return redirect("staff:order_detail", number=order.number)


@require_POST
@staff_required
def add_note(request: HttpRequest, number: str) -> HttpResponse:
    order = _order_or_404(number)
    form = NoteForm(request.POST)
    if not form.is_valid():
        return _detail(request, order, note_form=form, status=400)
    services.add_note(
        order_id=order.pk,
        order_number=order.number,
        who=_who(request),
        text=form.cleaned_data["text"],
    )
    messages.success(request, "Note added.")
    return redirect("staff:order_detail", number=order.number)


@require_POST
@staff_required
def resolve_review(request: HttpRequest, number: str) -> HttpResponse:
    order = _order_or_404(number)
    form = ResolveReviewForm(request.POST)
    if not form.is_valid():
        return _detail(request, order, resolve_form=form, status=400)
    try:
        services.resolve_review(
            order_id=order.pk,
            order_number=order.number,
            who=_who(request),
            note=form.cleaned_data["note"],
        )
    except services.NothingToDo:
        messages.info(request, "This order isn't flagged any more.")
    else:
        messages.success(request, "Review resolved. Your note is saved on the order.")
    return redirect("staff:order_detail", number=order.number)


@require_GET
@staff_required
def packing_slip(request: HttpRequest, number: str) -> HttpResponse:
    order = _order_or_404(number)
    return render(
        request,
        "staff/packing_slip.html",
        {
            "order": order,
            "items": order.items.all(),
            "is_cod": order.payment_method == orders_selectors.PaymentMethod.COD,
        },
    )


@require_GET
@staff_required
def sales_report(request: HttpRequest) -> HttpResponse:
    form = SalesReportForm(request.GET or None)
    dates = form.dates()
    report = selectors.sales_report(*dates) if dates else None
    return render(
        request,
        "staff/sales_report.html",
        {"form": form, "report": report},
        status=200 if report else 400,
    )
