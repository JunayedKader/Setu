"""Thin views: parse input → call service/selector → render."""

from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, render

from apps.catalog import selectors


def product_list(request: HttpRequest) -> HttpResponse:
    # Filters, sorting and pagination arrive in Phase 3 (CAT-4).
    return render(request, "catalog/product_list.html", {"products": selectors.active_products()})


def product_detail(request: HttpRequest, slug: str) -> HttpResponse:
    # Inactive products 404 for customers (CAT acceptance).
    product = get_object_or_404(selectors.active_products(), slug=slug)
    return render(request, "catalog/product_detail.html", {"product": product})
