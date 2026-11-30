from django.apps import AppConfig


class CartConfig(AppConfig):
    name = "apps.cart"
    label = "cart"

    def ready(self) -> None:
        from apps.cart import receivers  # noqa: F401  (connects the login merge, CRT-2)
