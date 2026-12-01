"""Staff catalog pages under /staff/catalog/ (ADM-5): categories, products, variants, stock and
photos, for Staff and Admin.

Thin views: parse the form → call apps.staff.catalog_services (which calls the catalog or
inventory service and logs the StaffAction in the same transaction) → redirect with a message.
Every write is a POST. Nothing is deleted here except an empty category and a photo.
"""

from functools import wraps
from typing import Any, Literal

from django.contrib import messages
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils.cache import patch_vary_headers
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from apps.catalog import selectors as catalog_selectors
from apps.catalog import services as catalog_services
from apps.inventory import selectors as inventory_selectors
from apps.inventory import services as inventory_services
from apps.staff import catalog_services as services
from apps.staff.catalog_forms import (
    VARIANT_FIELD_MAP,
    AltTextForm,
    CategoryForm,
    ImageReplaceForm,
    ImageUploadForm,
    ProductFilterForm,
    ProductForm,
    StockAdjustmentForm,
    VariantForm,
    add_service_errors,
)
from apps.staff.views import _wants_results_only, _who, staff_required

PRODUCTS_PER_PAGE = 50


def _found(obj: Any) -> Any:
    if obj is None:
        raise Http404("Not found")
    return obj


# ---------------------------------------------------------------------------- categories
@require_GET
@staff_required
def category_list(request: HttpRequest) -> HttpResponse:
    return render(
        request,
        "staff/catalog/category_list.html",
        {"categories": catalog_selectors.staff_categories()},
    )


@require_http_methods(["GET", "POST"])
@staff_required
def category_create(request: HttpRequest) -> HttpResponse:
    form = CategoryForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            category = services.create_category(who=_who(request), **_category_values(form))
        except ValidationError as exc:
            add_service_errors(form, exc)
        else:
            messages.success(request, f"Category “{category.name}” added.")
            return redirect("staff:category_list")
    return render(
        request,
        "staff/catalog/category_form.html",
        {"form": form, "category": None},
        status=400 if form.is_bound else 200,
    )


def _category_values(form: CategoryForm) -> dict[str, Any]:
    data = form.cleaned_data
    return {"name": data["name"], "slug": data["slug"], "parent_id": data["parent"]}


@require_http_methods(["GET", "POST"])
@staff_required
def category_edit(request: HttpRequest, category_id: int) -> HttpResponse:
    category = _found(catalog_selectors.staff_category(category_id))
    initial = {"name": category.name, "slug": category.slug, "parent": category.parent_id}
    form = CategoryForm(request.POST or None, initial=initial, category_id=category.pk)
    if request.method == "POST" and form.is_valid():
        try:
            changed = services.update_category(
                who=_who(request), category_id=category.pk, **_category_values(form)
            )
        except ValidationError as exc:
            add_service_errors(form, exc)
        else:
            messages.success(request, "Category saved." if changed else "Nothing changed.")
            return redirect("staff:category_list")
    return render(
        request,
        "staff/catalog/category_form.html",
        {"form": form, "category": category},
        status=400 if form.is_bound else 200,
    )


@require_POST
@staff_required
def category_delete(request: HttpRequest, category_id: int) -> HttpResponse:
    try:
        name = services.delete_category(who=_who(request), category_id=category_id)
    except ObjectDoesNotExist as exc:
        raise Http404("No such category") from exc
    except catalog_services.CategoryNotEmpty:
        messages.error(
            request,
            "Not deleted: the category still has products or subcategories. "
            "Move them to another category first.",
        )
        return redirect("staff:category_edit", category_id=category_id)
    messages.success(request, f"Category “{name}” deleted.")
    return redirect("staff:category_list")


# ---------------------------------------------------------------------------- products
@require_GET
@staff_required
def product_list(request: HttpRequest) -> HttpResponse:
    """Search and filter; HTMX swaps only `#results` (same pattern as the order list)."""
    form = ProductFilterForm(request.GET or None)
    filters = form.to_filters() if request.GET else catalog_selectors.StaffProductFilters()
    page = Paginator(catalog_selectors.staff_products(filters), PRODUCTS_PER_PAGE).get_page(
        request.GET.get("page")
    )
    context = {
        "form": form,
        "page": page,
        "products": page.object_list,
        "is_filtered": any(v for k, v in request.GET.items() if k != "page"),
    }
    template = (
        "staff/catalog/_product_results.html"
        if _wants_results_only(request)
        else "staff/catalog/product_list.html"
    )
    response = render(request, template, context)
    patch_vary_headers(response, ["HX-Request"])
    return response


def _product_values(form: ProductForm) -> dict[str, Any]:
    data = form.cleaned_data
    return {
        "name": data["name"],
        "slug": data["slug"],
        "description": data["description"],
        "category_id": data["category"],
        "is_active": data["is_active"],
    }


@require_http_methods(["GET", "POST"])
@staff_required
def product_create(request: HttpRequest) -> HttpResponse:
    form = ProductForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            product = services.create_product(who=_who(request), **_product_values(form))
        except ValidationError as exc:
            add_service_errors(form, exc)
        else:
            messages.success(
                request,
                f"Product “{product.name}” added. Customers see it once it has a variant.",
            )
            return redirect("staff:product_detail", product_id=product.pk)
    return render(
        request,
        "staff/catalog/product_create.html",
        {"form": form},
        status=400 if form.is_bound else 200,
    )


def _product_page(
    request: HttpRequest,
    product: Any,
    *,
    form: ProductForm | None = None,
    upload_form: ImageUploadForm | None = None,
    status: int = 200,
) -> HttpResponse:
    initial = {
        "name": product.name,
        "slug": product.slug,
        "description": product.description,
        "category": product.category_id,
        "is_active": product.is_active,
    }
    context = {
        "product": product,
        "form": form or ProductForm(initial=initial),
        "variants": product.variants.all(),
        "images": product.images.all(),
        "upload_form": upload_form or ImageUploadForm(),
    }
    return render(request, "staff/catalog/product_detail.html", context, status=status)


@require_http_methods(["GET", "POST"])
@staff_required
def product_detail(request: HttpRequest, product_id: int) -> HttpResponse:
    """The product's edit page: its fields, variants (with stock) and photos."""
    product = _found(catalog_selectors.staff_product(product_id))
    if request.method == "GET":
        return _product_page(request, product)
    form = ProductForm(request.POST)
    if form.is_valid():
        try:
            changed = services.update_product(
                who=_who(request), product_id=product.pk, **_product_values(form)
            )
        except ValidationError as exc:
            add_service_errors(form, exc)
        else:
            messages.success(request, "Product saved." if changed else "Nothing changed.")
            return redirect("staff:product_detail", product_id=product.pk)
    return _product_page(request, product, form=form, status=400)


@require_POST
@staff_required
def product_active(
    request: HttpRequest, product_id: int, action: Literal["activate", "deactivate"]
) -> HttpResponse:
    product = _found(catalog_selectors.staff_product(product_id))
    active = action == "activate"
    changed = services.set_product_active(
        who=_who(request), product_id=product.pk, name=product.name, active=active
    )
    if not changed:
        messages.info(request, "Nothing to do: someone already did that.")
    elif active:
        messages.success(request, "Product reactivated. Customers can see it again.")
    else:
        messages.success(
            request, "Product deactivated. Customers can't see or order it; orders keep their copy."
        )
    return redirect("staff:product_detail", product_id=product.pk)


def admin_required(view: Any) -> Any:
    """Staff pages that only an Admin may use (logged-in staff get 403)."""

    @wraps(view)
    @staff_required
    def wrapper(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if not getattr(request.user, "is_admin", False):
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return wrapper


@require_http_methods(["GET", "POST"])
@admin_required
def product_delete(request: HttpRequest, product_id: int) -> HttpResponse:
    """GET: what will be removed, and a confirm button. POST: delete it (ADM-5, Admin only,
    never-ordered products only; anything else is deactivated instead)."""
    product = _found(catalog_selectors.staff_product(product_id))
    if request.method == "POST":
        try:
            name = services.delete_product(who=_who(request), product_id=product.pk)
        except ObjectDoesNotExist as exc:
            raise Http404("No such product") from exc
        except catalog_services.ProductInUse:
            messages.error(
                request,
                "Not deleted: this product has been ordered, and order history needs it. "
                "Deactivate it instead.",
            )
            return redirect("staff:product_detail", product_id=product.pk)
        messages.success(request, f"Product “{name}” deleted.")
        return redirect("staff:product_list")
    return render(
        request,
        "staff/catalog/product_delete.html",
        {"product": product, "preview": catalog_services.delete_preview(product_id=product.pk)},
    )


# ---------------------------------------------------------------------------- variants
def _variant_values(form: VariantForm, existing: dict[str, str] | None = None) -> dict[str, Any]:
    data = form.cleaned_data
    return {
        "sku": data["sku"].strip(),
        "attributes": form.attributes(existing),
        "price_paisa": data["price"],
        "compare_at_price_paisa": data["compare_at_price"],
    }


@require_http_methods(["GET", "POST"])
@staff_required
def variant_create(request: HttpRequest, product_id: int) -> HttpResponse:
    product = _found(catalog_selectors.staff_product(product_id))
    form = VariantForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            variant = services.create_variant(
                who=_who(request), product_id=product.pk, **_variant_values(form)
            )
        except ValidationError as exc:
            add_service_errors(form, exc, VARIANT_FIELD_MAP)
        else:
            messages.success(request, f"Variant {variant.sku} added. Add its stock below.")
            return redirect("staff:variant_detail", variant_id=variant.pk)
    return render(
        request,
        "staff/catalog/variant_create.html",
        {"form": form, "product": product},
        status=400 if form.is_bound else 200,
    )


def _variant_page(
    request: HttpRequest,
    variant: Any,
    *,
    form: VariantForm | None = None,
    stock_form: StockAdjustmentForm | None = None,
    status: int = 200,
) -> HttpResponse:
    context = {
        "variant": variant,
        "product": variant.product,
        "form": form or VariantForm(initial=VariantForm.initial_for(variant)),
        "stock_form": stock_form or StockAdjustmentForm(),
        "adjustments": inventory_selectors.recent_adjustments(variant.pk),
        "other_attributes": {
            k: v for k, v in variant.attributes.items() if k not in ("size", "colour")
        },
    }
    return render(request, "staff/catalog/variant_detail.html", context, status=status)


@require_http_methods(["GET", "POST"])
@staff_required
def variant_detail(request: HttpRequest, variant_id: int) -> HttpResponse:
    variant = _found(catalog_selectors.staff_variant(variant_id))
    if request.method == "GET":
        return _variant_page(request, variant)
    form = VariantForm(request.POST)
    if form.is_valid():
        try:
            changed = services.update_variant(
                who=_who(request),
                variant_id=variant.pk,
                **_variant_values(form, variant.attributes),
            )
        except ValidationError as exc:
            add_service_errors(form, exc, VARIANT_FIELD_MAP)
        else:
            messages.success(request, "Variant saved." if changed else "Nothing changed.")
            return redirect("staff:variant_detail", variant_id=variant.pk)
    return _variant_page(request, variant, form=form, status=400)


@require_POST
@staff_required
def variant_stock(request: HttpRequest, variant_id: int) -> HttpResponse:
    variant = _found(catalog_selectors.staff_variant(variant_id))
    form = StockAdjustmentForm(request.POST)
    if not form.is_valid():
        return _variant_page(request, variant, stock_form=form, status=400)
    change, reason = form.cleaned_data["change"], form.cleaned_data["reason"].strip()
    try:
        services.adjust_stock(
            who=_who(request), variant_id=variant.pk, sku=variant.sku, delta=change, reason=reason
        )
    except inventory_services.InsufficientStock:
        variant = _found(catalog_selectors.staff_variant(variant_id))  # current stock
        form.add_error("change", f"Only {variant.stock} in stock: can't remove {-change}.")
        return _variant_page(request, variant, stock_form=form, status=400)
    messages.success(request, f"Stock {'added' if change > 0 else 'removed'}: {change:+d}.")
    return redirect("staff:variant_detail", variant_id=variant.pk)


@require_POST
@staff_required
def variant_active(
    request: HttpRequest, variant_id: int, action: Literal["activate", "deactivate"]
) -> HttpResponse:
    variant = _found(catalog_selectors.staff_variant(variant_id))
    active = action == "activate"
    changed = services.set_variant_active(
        who=_who(request), variant_id=variant.pk, sku=variant.sku, active=active
    )
    if not changed:
        messages.info(request, "Nothing to do: someone already did that.")
    elif active:
        messages.success(request, f"Variant {variant.sku} reactivated.")
    else:
        messages.success(
            request, f"Variant {variant.sku} deactivated. Customers can't see or order it."
        )
    # The button sits on the product page and on the variant page; go back to where it was.
    if request.POST.get("next") == "product":
        return redirect("staff:product_detail", product_id=variant.product_id)
    return redirect("staff:variant_detail", variant_id=variant.pk)


# ---------------------------------------------------------------------------- photos
@require_POST
@staff_required
def image_upload(request: HttpRequest, product_id: int) -> HttpResponse:
    product = _found(catalog_selectors.staff_product(product_id))
    form = ImageUploadForm(request.POST, request.FILES)
    if form.is_valid():
        try:
            services.upload_image(
                who=_who(request),
                product_id=product.pk,
                product_name=product.name,
                image=form.cleaned_data["image"],
                alt_text=form.cleaned_data["alt_text"].strip(),
            )
        except ValidationError as exc:
            form.add_error("image", exc)
        else:
            messages.success(request, "Photo uploaded. Its thumbnail is made in a moment.")
            return redirect("staff:product_detail", product_id=product.pk)
    return _product_page(request, product, upload_form=form, status=400)


def _image_page(
    request: HttpRequest,
    image: Any,
    *,
    alt_form: AltTextForm | None = None,
    replace_form: ImageReplaceForm | None = None,
    status: int = 200,
) -> HttpResponse:
    context = {
        "image": image,
        "product": image.product,
        "alt_form": alt_form or AltTextForm(initial={"alt_text": image.alt_text}),
        "replace_form": replace_form or ImageReplaceForm(),
    }
    return render(request, "staff/catalog/image_detail.html", context, status=status)


@require_http_methods(["GET", "POST"])
@staff_required
def image_detail(request: HttpRequest, image_id: int) -> HttpResponse:
    """One photo: edit its alt text (POST here), replace its file or delete it."""
    image = _found(catalog_selectors.staff_image(image_id))
    if request.method == "GET":
        return _image_page(request, image)
    form = AltTextForm(request.POST)
    if not form.is_valid():
        return _image_page(request, image, alt_form=form, status=400)
    changed = services.update_image_alt_text(
        who=_who(request),
        image_id=image.pk,
        product_name=image.product.name,
        alt_text=form.cleaned_data["alt_text"].strip(),
    )
    messages.success(request, "Alt text saved." if changed else "Nothing changed.")
    return redirect("staff:product_detail", product_id=image.product_id)


@require_POST
@staff_required
def image_replace(request: HttpRequest, image_id: int) -> HttpResponse:
    image = _found(catalog_selectors.staff_image(image_id))
    form = ImageReplaceForm(request.POST, request.FILES)
    if form.is_valid():
        try:
            services.replace_image(
                who=_who(request),
                image_id=image.pk,
                product_name=image.product.name,
                image=form.cleaned_data["image"],
            )
        except ValidationError as exc:
            form.add_error("image", exc)
        else:
            messages.success(request, "Photo replaced. The old file is removed.")
            return redirect("staff:product_detail", product_id=image.product_id)
    return _image_page(request, image, replace_form=form, status=400)


@require_POST
@staff_required
def image_delete(request: HttpRequest, image_id: int) -> HttpResponse:
    image = _found(catalog_selectors.staff_image(image_id))
    product_id = services.delete_image(
        who=_who(request), image_id=image.pk, product_name=image.product.name
    )
    messages.success(request, "Photo deleted.")
    return redirect("staff:product_detail", product_id=product_id)


@require_POST
@staff_required
def image_move(
    request: HttpRequest, image_id: int, direction: Literal["up", "down"]
) -> HttpResponse:
    """Move a photo one place. With HTMX only the photo list is swapped; without it, a normal
    POST and a redirect back to the product."""
    image = _found(catalog_selectors.staff_image(image_id))
    services.move_image(
        who=_who(request), image_id=image.pk, product_name=image.product.name, direction=direction
    )
    if request.headers.get("HX-Request") == "true":
        return render(
            request,
            "staff/catalog/_photos.html",
            {
                "product": image.product,
                "images": catalog_selectors.product_images(image.product_id),
            },
        )
    return redirect("staff:product_detail", product_id=image.product_id)
