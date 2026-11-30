"""Order pages under /orders/ (ORD-7, ORD-8). Checkout stays under /checkout/ (urls.py)."""

from django.urls import path

from apps.orders import views

app_name = "order_pages"

urlpatterns = [
    path("", views.order_list, name="list"),
    # Signed links from order emails; listed first so "link" is never read as an order number.
    path("link/<str:token>/", views.linked_order, name="link"),
    path("link/<str:token>/cancel/", views.linked_order_cancel, name="link_cancel"),
    path("<str:number>/", views.order_detail, name="detail"),
    path("<str:number>/cancel/", views.order_cancel, name="cancel"),
    path("<str:number>/reorder/", views.reorder, name="reorder"),
]
