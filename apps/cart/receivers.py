"""Signal receivers. Connected in CartConfig.ready()."""

from typing import Any

from django.contrib import messages
from django.contrib.auth.signals import user_logged_in
from django.dispatch import receiver
from django.http import HttpRequest

from apps.cart import services


@receiver(user_logged_in, dispatch_uid="cart.merge_guest_cart")
def merge_guest_cart_on_login(
    sender: Any, request: HttpRequest | None, user: Any, **kwargs: Any
) -> None:
    """CRT-2: every login (the login form, and the automatic login after registering) merges the
    guest cart. A signal keeps the accounts app free of any cart code."""
    if request is None or not hasattr(request, "session"):
        return
    for warning in services.merge_guest_cart(request.session, user_id=user.pk):
        # fail_silently: logins from tests or the shell have no message storage.
        messages.warning(request, warning.text, fail_silently=True)
