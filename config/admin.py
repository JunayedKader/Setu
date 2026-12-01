"""The base class for every ModelAdmin in Setu: logs each admin write as a StaffAction (ADM-4).

Django's admin already calls log_addition / log_change / log_deletions for every add, change
and delete (including inline edits and the "delete selected" action), inside the same request
transaction as the write. Hooking those three methods means no admin can forget to log.
tests/test_staff_permissions.py fails if a registered admin doesn't use this class.
"""

from collections.abc import Iterable
from typing import Any

from django.contrib import admin
from django.http import HttpRequest

from apps.staff import services as staff_services


def _who(request: HttpRequest) -> staff_services.Who:
    user = request.user
    return staff_services.Who(id=user.pk, email=getattr(user, "email", "") or "staff")


class LoggedModelAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    def log_addition(self, request: HttpRequest, obj: Any, message: Any) -> Any:
        entry = super().log_addition(request, obj, message)
        staff_services.log_admin(who=_who(request), action="add", obj=obj, message=message)
        return entry

    def log_change(self, request: HttpRequest, obj: Any, message: Any) -> Any:
        entry = super().log_change(request, obj, message)
        staff_services.log_admin(who=_who(request), action="change", obj=obj, message=message)
        return entry

    def log_deletions(self, request: HttpRequest, queryset: Iterable[Any]) -> Any:
        # Called before the rows are deleted, so each object still has its pk and name.
        objects = list(queryset)
        entries = super().log_deletions(request, objects)  # type: ignore[arg-type]
        for obj in objects:
            staff_services.log_admin(who=_who(request), action="delete", obj=obj)
        return entries
