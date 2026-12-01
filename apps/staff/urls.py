from django.urls import path, re_path

from apps.staff import catalog_views as catalog
from apps.staff import views

app_name = "staff"

# ADM-5. IDs, not slugs, in the URLs: staff can change a slug.
catalog_urls = [
    path("catalog/", catalog.product_list, name="catalog_home"),
    path("catalog/categories/", catalog.category_list, name="category_list"),
    path("catalog/categories/new/", catalog.category_create, name="category_create"),
    path("catalog/categories/<int:category_id>/", catalog.category_edit, name="category_edit"),
    path(
        "catalog/categories/<int:category_id>/delete/",
        catalog.category_delete,
        name="category_delete",
    ),
    path("catalog/products/", catalog.product_list, name="product_list"),
    path("catalog/products/new/", catalog.product_create, name="product_create"),
    path("catalog/products/<int:product_id>/", catalog.product_detail, name="product_detail"),
    re_path(
        r"^catalog/products/(?P<product_id>[0-9]+)/(?P<action>activate|deactivate)/$",
        catalog.product_active,
        name="product_active",
    ),
    path(
        "catalog/products/<int:product_id>/delete/",
        catalog.product_delete,
        name="product_delete",
    ),
    path(
        "catalog/products/<int:product_id>/variants/new/",
        catalog.variant_create,
        name="variant_create",
    ),
    path("catalog/products/<int:product_id>/photos/", catalog.image_upload, name="image_upload"),
    path("catalog/variants/<int:variant_id>/", catalog.variant_detail, name="variant_detail"),
    path("catalog/variants/<int:variant_id>/stock/", catalog.variant_stock, name="variant_stock"),
    re_path(
        r"^catalog/variants/(?P<variant_id>[0-9]+)/(?P<action>activate|deactivate)/$",
        catalog.variant_active,
        name="variant_active",
    ),
    path("catalog/photos/<int:image_id>/", catalog.image_detail, name="image_detail"),
    path("catalog/photos/<int:image_id>/replace/", catalog.image_replace, name="image_replace"),
    path("catalog/photos/<int:image_id>/delete/", catalog.image_delete, name="image_delete"),
    re_path(
        r"^catalog/photos/(?P<image_id>[0-9]+)/move/(?P<direction>up|down)/$",
        catalog.image_move,
        name="image_move",
    ),
]

urlpatterns = [
    *catalog_urls,
    path("", views.home, name="home"),
    path("orders/", views.order_list, name="order_list"),
    path("orders/<str:number>/", views.order_detail, name="order_detail"),
    path("orders/<str:number>/packing-slip/", views.packing_slip, name="packing_slip"),
    path("orders/<str:number>/notes/", views.add_note, name="add_note"),
    path("orders/<str:number>/resolve-review/", views.resolve_review, name="resolve_review"),
    path("orders/<str:number>/<slug:key>/", views.order_action, name="order_action"),
    path("reports/sales/", views.sales_report, name="sales_report"),
]
