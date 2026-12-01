"""The staff action log (ADM-4) in the admin: Admin only, read-only."""

from typing import Any

from django.contrib import admin
from django.http import HttpRequest

from apps.staff.models import StaffAction
from config.admin import LoggedModelAdmin


@admin.register(StaffAction)
class StaffActionAdmin(LoggedModelAdmin):
    list_display = ("created_at", "actor_email", "action", "object_type", "object_repr")
    list_filter = ("action", "object_type")
    search_fields = ("actor_email", "object_repr", "object_id")
    date_hierarchy = "created_at"
    readonly_fields = (
        "created_at",
        "actor",
        "actor_email",
        "action",
        "object_type",
        "object_id",
        "object_repr",
        "detail",
    )

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False
