from django.urls import path

from apps.staff import views

app_name = "staff"

urlpatterns = [
    path("", views.home, name="home"),
    path("orders/", views.order_list, name="order_list"),
    path("orders/<str:number>/", views.order_detail, name="order_detail"),
    path("orders/<str:number>/packing-slip/", views.packing_slip, name="packing_slip"),
    path("orders/<str:number>/notes/", views.add_note, name="add_note"),
    path("orders/<str:number>/resolve-review/", views.resolve_review, name="resolve_review"),
    path("orders/<str:number>/<slug:key>/", views.order_action, name="order_action"),
    path("reports/sales/", views.sales_report, name="sales_report"),
]
