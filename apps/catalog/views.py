"""Thin views: parse input → call service/selector → render."""

from django.core.paginator import Paginator
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils.cache import patch_vary_headers

from apps.catalog import selectors
from apps.catalog.forms import ProductFilterForm


def _wants_results_only(request: HttpRequest) -> bool:
    """HTMX filter/pagination requests get just the results block. A history restore (back button
    after htmx's cache is gone) needs the whole page, so it gets the full template."""
    return (
        request.headers.get("HX-Request") == "true"
        and request.headers.get("HX-History-Restore-Request") != "true"
    )


def product_list(request: HttpRequest) -> HttpResponse:
    """CAT-4 filters/sort/pagination and CAT-6 search, all from the query string.

    Without JavaScript the filter form is a plain GET; with HTMX only `#results` is swapped and
    the URL is updated, so a filtered page can still be bookmarked and shared.
    """
    form = ProductFilterForm(request.GET or None)
    filters = form.to_filters() if request.GET else selectors.ProductFilters()
    page = Paginator(selectors.product_list(filters), selectors.PAGE_SIZE).get_page(
        request.GET.get("page")
    )
    context = {
        "form": form,
        "filters": filters,
        "page": page,
        "products": page.object_list,
        "categories": selectors.category_tree(),
        "current_category": (
            selectors.category_by_slug(filters.category_slug) if filters.category_slug else None
        ),
        # Filters that narrow the list (not category, sort or page): empty state and "Clear".
        "is_filtered": any(
            value for key, value in request.GET.items() if key not in {"page", "category", "sort"}
        ),
    }
    template = (
        "catalog/_results.html" if _wants_results_only(request) else "catalog/product_list.html"
    )
    response = render(request, template, context)
    # The same URL answers with a fragment or a full page: caches must keep them apart.
    patch_vary_headers(response, ["HX-Request"])
    return response


def product_detail(request: HttpRequest, slug: str) -> HttpResponse:
    # Inactive products 404 for customers (CAT acceptance); order history keeps its own copy.
    product = selectors.product_for_customer(slug)
    if product is None:
        raise Http404("No such product")
    return render(request, "catalog/product_detail.html", {"product": product})
