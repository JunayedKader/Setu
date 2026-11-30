from django.urls import path

from apps.orders import views

app_name = "orders"

urlpatterns = [
    path("", views.checkout, name="checkout"),
    path("address/", views.address, name="address"),
    path("shipping/", views.shipping, name="shipping"),
    path("payment/", views.payment, name="payment"),
    path("review/", views.review, name="review"),
    path("placed/<str:number>/", views.placed, name="placed"),
]
