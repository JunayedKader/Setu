"""Django admin for catalog management (Phase 3; staff permissions and ADM-1 polish: Phase 9).

Stock is read-only here: it changes only through inventory (Inventory → Stock adjustments),
which logs who changed it, by how much and why (INV-4).
"""

from typing import Any

from django.contrib import admin
from django.forms import BaseInlineFormSet, ModelForm
from django.http import HttpRequest
from django.utils.html import format_html

from apps.catalog import services
from apps.catalog.models import Category, Product, ProductImage, Variant


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ("name", "slug", "parent")
    list_filter = ("parent",)
    search_fields = ("name", "slug")
    prepopulated_fields = {"slug": ("name",)}  # noqa: RUF012 — Django admin API

    def formfield_for_foreignkey(self, db_field: Any, request: HttpRequest, **kwargs: Any) -> Any:
        # Only top-level categories can be parents (CAT-1); Category.clean() enforces it too.
        if db_field.name == "parent":
            kwargs["queryset"] = Category.objects.filter(parent__isnull=True)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


class VariantInline(admin.TabularInline):  # type: ignore[type-arg]
    model = Variant
    extra = 0
    fields = ("sku", "attributes", "price_paisa", "compare_at_price_paisa", "stock")
    readonly_fields = ("stock",)  # change it via Inventory → Stock adjustments


class ProductImageInline(admin.TabularInline):  # type: ignore[type-arg]
    model = ProductImage
    extra = 1
    fields = ("preview", "image", "alt_text", "position", "thumbnail")
    readonly_fields = ("preview", "thumbnail")

    @admin.display(description="Preview")
    def preview(self, obj: ProductImage) -> str:
        if not obj.pk or not obj.image:
            return "—"
        return format_html('<img src="{}" alt="" style="max-height:80px">', obj.display_url)


@admin.register(Variant)
class VariantAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    """Mainly a search target for the stock-adjustment form (autocomplete by SKU or product)."""

    list_display = ("sku", "product", "price_paisa", "stock")
    list_select_related = ("product",)
    search_fields = ("sku", "product__name")
    readonly_fields = ("stock",)


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ("name", "category", "is_active", "created_at")
    list_filter = ("is_active", "category")
    search_fields = ("name", "slug", "variants__sku")
    prepopulated_fields = {"slug": ("name",)}  # noqa: RUF012 — Django admin API
    list_select_related = ("category", "category__parent")
    exclude = ("search_vector",)  # computed by Postgres
    inlines = (VariantInline, ProductImageInline)

    def save_formset(
        self,
        request: HttpRequest,
        form: ModelForm,  # type: ignore[type-arg]
        formset: BaseInlineFormSet,  # type: ignore[type-arg]
        change: bool,
    ) -> None:
        super().save_formset(request, form, formset, change)
        if formset.model is ProductImage:
            # CAT-7: new images and replaced files get a (new) thumbnail, made by the worker.
            replaced = [obj for obj, fields in formset.changed_objects if "image" in fields]
            for obj in [*formset.new_objects, *replaced]:
                services.image_saved(image_id=obj.pk)
