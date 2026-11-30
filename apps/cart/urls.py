from django.urls import path

from apps.cart import views

app_name = "cart"

urlpatterns = [
    path("", views.cart_detail, name="detail"),
    path("add/", views.cart_add, name="add"),
    path("<int:variant_id>/update/", views.cart_update, name="update"),
    path("<int:variant_id>/remove/", views.cart_remove, name="remove"),
]
