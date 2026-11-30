"""Celery tasks for payments."""

from typing import Any

from celery import shared_task

from apps.payments import services


@shared_task
def deliver_fake_webhook(payload: dict[str, Any], signature: str) -> str:
    """The fake provider's server-to-server webhook delivery."""
    return services.handle_webhook(provider="fake", payload=payload, signature=signature).value
