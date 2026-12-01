"""Celery tasks for the catalog."""

from celery import shared_task


@shared_task(autoretry_for=(OSError,), retry_backoff=True, retry_backoff_max=300, max_retries=5)
def generate_thumbnail(image_id: int) -> bool:
    """CAT-7. Retries if object storage is unreachable (connection errors are OSError)."""
    # Imported here: services imports this module to queue the task.
    from apps.catalog import services

    return services.generate_thumbnail(image_id=image_id)


@shared_task(autoretry_for=(OSError,), retry_backoff=True, retry_backoff_max=300, max_retries=5)
def delete_files(names: list[str]) -> int:
    """ADM-5: remove a replaced or deleted photo's files from object storage. Queued after
    commit. Deleting a file that's already gone is a no-op in S3, so retries are safe."""
    from django.core.files.storage import default_storage

    for name in names:
        default_storage.delete(name)
    return len(names)
