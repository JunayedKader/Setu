from django.contrib import admin
from django.urls import include, path

from config import health, styleguide
from config.observability import metrics

urlpatterns = [
    path("healthz", health.healthz, name="healthz"),
    path("readyz", health.readyz, name="readyz"),
    # Prometheus scrapes this on the pod directly; nginx and the gateway never forward it.
    path("metrics", metrics.metrics, name="metrics"),
    path("styleguide", styleguide.styleguide, name="styleguide"),
    path("admin/", admin.site.urls),
    path("accounts/", include("apps.accounts.urls")),
    path("cart/", include("apps.cart.urls")),
    path("checkout/", include("apps.orders.urls")),
    path("orders/", include("apps.orders.order_urls")),
    path("payments/", include("apps.payments.urls")),
    path("staff/", include("apps.staff.urls")),
    path("", include("apps.catalog.urls")),
]
