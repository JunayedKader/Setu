"""Celery tasks for orders."""

from celery import shared_task

from apps.orders import services


@shared_task
def expire_reservations() -> int:
    """Run by Celery beat every minute (CELERY_BEAT_SCHEDULE): INV-2 and INV-5.

    Safe if two runs overlap: each order is locked and re-checked before it changes.
    """
    return services.expire_stale_orders()
