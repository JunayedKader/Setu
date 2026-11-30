"""Thin views: parse input → call service/selector → render."""

from django.core.paginator import Paginator
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import render

from apps.catalog import selectors
from apps.catalog.forms import ProductFilterForm


def product_list(request: HttpRequest) -> HttpResponse:
    """CAT-4 filters/sort/pagination and CAT-6 search, all from the query string."""
    form = ProductFilterForm(request.GET or None)
    filters = form.to_filters() if request.GET else selectors.ProductFilters()
    page = Paginator(selectors.product_list(filters), selectors.PAGE_SIZE).get_page(
        request.GET.get("page")
    )
    # The current filters without `page`, for the pagination links.
    params = request.GET.copy()
    params.pop("page", None)
    context = {
        "form": form,
        "filters": filters,
        "page": page,
        "products": page.object_list,
        "categories": selectors.category_tree(),
        "current_category": (
            selectors.category_by_slug(filters.category_slug) if filters.category_slug else None
        ),
        "querystring": params.urlencode(),
    }
    return render(request, "catalog/product_list.html", context)


def product_detail(request: HttpRequest, slug: str) -> HttpResponse:
    # Inactive products 404 for customers (CAT acceptance); order history keeps its own copy.
    product = selectors.product_for_customer(slug)
    if product is None:
        raise Http404("No such product")
    return render(request, "catalog/product_detail.html", {"product": product})
