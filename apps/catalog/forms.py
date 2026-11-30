from typing import Any

from django import forms

from apps.catalog.selectors import SORTS, ProductFilters, Sort


class ProductFilterForm(forms.Form):
    """CAT-4 / CAT-6 query-string options. Prices are entered in whole taka."""

    q = forms.CharField(required=False, max_length=100, label="Search")
    category = forms.SlugField(required=False)
    min_price = forms.IntegerField(required=False, min_value=0, label="Min price (৳)")
    max_price = forms.IntegerField(required=False, min_value=0, label="Max price (৳)")
    in_stock = forms.BooleanField(required=False, label="In stock only")
    sort = forms.ChoiceField(required=False, choices=list(SORTS.items()))

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        low, high = data.get("min_price"), data.get("max_price")
        if low is not None and high is not None and low > high:
            self.add_error("max_price", "Max price must be at least the min price.")
        return data

    def to_filters(self) -> ProductFilters:
        """The selector's filters. Invalid input falls back to "no filter" rather than an error
        page; the form still shows the error next to the field."""
        data = self.cleaned_data if self.is_valid() else {}
        query = data.get("q") or ""
        sort: Sort = data.get("sort") or ("relevance" if query else "newest")
        low, high = data.get("min_price"), data.get("max_price")
        return ProductFilters(
            category_slug=data.get("category") or None,
            min_price_paisa=low * 100 if low is not None else None,
            max_price_paisa=high * 100 if high is not None else None,
            in_stock=bool(data.get("in_stock")),
            query=query,
            sort=sort,
        )
