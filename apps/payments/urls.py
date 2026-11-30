from django.urls import path

from apps.payments import views

app_name = "payments"

urlpatterns = [
    path("fake/pay/<str:txn_id>/", views.fake_pay, name="fake_pay"),
    path("return/<str:txn_id>/", views.payment_return, name="return"),
    path("retry/<str:txn_id>/", views.retry, name="retry"),
    # Server-to-server: the fake provider's webhook and SSLCommerz's IPN (`ipn_url`).
    path("webhook/<str:provider>/", views.webhook, name="webhook"),
]
