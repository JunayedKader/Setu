"""Celery tasks for the catalog."""

from celery import shared_task


@shared_task(autoretry_for=(OSError,), retry_backoff=True, retry_backoff_max=300, max_retries=5)
def generate_thumbnail(image_id: int) -> bool:
    """CAT-7. Retries if object storage is unreachable (connection errors are OSError)."""
    # Imported here: services imports this module to queue the task.
    from apps.catalog import services

    return services.generate_thumbnail(image_id=image_id)
