"""Data and simple properties only. Business logic belongs in services.py.

These models hold customers' database carts. Guests use a session cart, and both sit behind
one CartService in Phase 4. The Phase 1 walking skeleton uses only the session cart.
"""

from typing import ClassVar

from django.conf import settings
from django.db import models
from django.db.models import Q


class Cart(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"Cart of {self.user}"


class CartItem(models.Model):
    cart = models.ForeignKey(Cart, on_delete=models.CASCADE, related_name="items")
    variant = models.ForeignKey("catalog.Variant", on_delete=models.CASCADE, related_name="+")
    quantity = models.PositiveSmallIntegerField()
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints: ClassVar = [
            models.UniqueConstraint(fields=["cart", "variant"], name="cart_item_unique_variant"),
            # CRT-3: 1 to 10 per line (the stock cap is enforced in CartService).
            models.CheckConstraint(
                condition=Q(quantity__gte=1, quantity__lte=10), name="cart_item_quantity_1_10"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.quantity} x {self.variant_id}"
