from django.apps import AppConfig


class StaffConfig(AppConfig):
    """Staff pages (fulfilment view, packing slip, sales report) and the staff action log.

    An interface layer: no business rules of its own. It calls the orders, payments and catalog
    services/selectors and logs every staff action (ADM-2 … ADM-4).
    """

    name = "apps.staff"
    label = "staff"
