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
from config.admin import LoggedModelAdmin


@admin.register(Category)
class CategoryAdmin(LoggedModelAdmin):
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
    fields = ("sku", "attributes", "price_paisa", "compare_at_price_paisa", "stock", "is_active")
    readonly_fields = ("stock",)  # change it via Inventory → Stock adjustments


class ProductImageForm(ModelForm):  # type: ignore[type-arg]
    """The website's upload rules (ADM-5: JPEG, PNG or WebP, at most 5 MB) in the admin too."""

    def clean_image(self) -> Any:
        image = self.cleaned_data.get("image")
        if image and "image" in self.changed_data:
            services.validate_image(image)
        return image


class ProductImageInline(admin.TabularInline):  # type: ignore[type-arg]
    model = ProductImage
    form = ProductImageForm
    extra = 1
    fields = ("preview", "image", "alt_text", "position", "thumbnail")
    readonly_fields = ("preview", "thumbnail")

    @admin.display(description="Preview")
    def preview(self, obj: ProductImage) -> str:
        if not obj.pk or not obj.image:
            return "—"
        return format_html('<img src="{}" alt="" style="max-height:80px">', obj.display_url)


@admin.register(Variant)
class VariantAdmin(LoggedModelAdmin):
    """Mainly a search target for the stock-adjustment form (autocomplete by SKU or product)."""

    list_display = ("sku", "product", "price_paisa", "stock", "is_active")
    list_filter = ("is_active",)
    list_select_related = ("product",)
    search_fields = ("sku", "product__name")
    readonly_fields = ("stock",)


@admin.register(Product)
class ProductAdmin(LoggedModelAdmin):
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
        if formset.model is not ProductImage:
            super().save_formset(request, form, formset, change)
            return
        # The files a replaced photo had, read before the save overwrites them (ADM-5: removed
        # from storage after commit). Deleted photos are covered by catalog.receivers.
        replacing = [
            f.instance.pk
            for f in formset.forms
            if f.instance.pk and "image" in f.changed_data and f not in formset.deleted_forms
        ]
        old_files = list(
            ProductImage.objects.filter(pk__in=replacing).values_list("image", "thumbnail")
        )
        super().save_formset(request, form, formset, change)
        # CAT-7: new images and replaced files get a (new) thumbnail, made by the worker.
        replaced = [obj for obj, fields in formset.changed_objects if "image" in fields]
        # The old thumbnail is about to be deleted: show the new original until the new one
        # is made (same as catalog.services.replace_image).
        ProductImage.objects.filter(pk__in=[obj.pk for obj in replaced]).update(thumbnail="")
        for obj in [*formset.new_objects, *replaced]:
            services.image_saved(image_id=obj.pk)
        services.remove_files_after_commit(name for pair in old_files for name in pair)
