from django.urls import path

from apps.payments import views

app_name = "payments"

urlpatterns = [
    path("fake/pay/<str:txn_id>/", views.fake_pay, name="fake_pay"),
    path("return/<str:txn_id>/", views.payment_return, name="return"),
    path("webhook/<str:provider>/", views.webhook, name="webhook"),
]
