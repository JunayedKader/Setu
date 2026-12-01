"""Data and simple properties only. Business logic belongs in services.py."""

from typing import ClassVar

from django.conf import settings
from django.db import models


class StaffAction(models.Model):
    """ADM-4: one thing a staff member or admin did, written in the same transaction as the act.

    Covers the fulfilment view (order transitions, notes, resolving a review) and every add,
    change and delete in the Django admin. Append-only: nothing edits or deletes these rows.
    """

    # The account is kept for filtering; the email is copied so the entry still says who it
    # was if the account is later changed or deactivated.
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    actor_email = models.CharField(max_length=254)
    # e.g. "order.ship", "order.note", "order.resolve_review", "admin.add", "admin.change"
    action = models.CharField(max_length=64)
    object_type = models.CharField(max_length=100)  # "<app_label>.<model>", e.g. orders.order
    object_id = models.CharField(max_length=64)
    object_repr = models.CharField(max_length=200)  # e.g. the order number or product name
    detail = models.JSONField(default=dict, blank=True)  # reason, target status, change message
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering: ClassVar = ["-created_at", "-pk"]
        indexes: ClassVar = [
            models.Index(fields=["object_type", "object_id"], name="staff_action_object_idx"),
            models.Index(fields=["created_at"], name="staff_action_created_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.actor_email}: {self.action} {self.object_repr}"
