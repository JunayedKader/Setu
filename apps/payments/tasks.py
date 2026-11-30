"""Celery tasks for payments. Every provider API call runs here, except create_session (see
services.start_payment). Tasks are safe to run twice: the services they call are idempotent."""

import logging
from typing import Any

from celery import Task, shared_task

from apps.payments import services
from apps.payments.providers.base import NotSupported, ProviderError

logger = logging.getLogger(__name__)

# Provider down → retry with exponential backoff (+ jitter): ~1, 2, 4, 8, 16 minutes.
REFUND_MAX_RETRIES = 5
_BACKOFF_BASE_SECONDS = 60


@shared_task
def deliver_fake_webhook(payload: dict[str, Any], signature: str) -> str:
    """The fake provider's server-to-server webhook delivery."""
    return services.handle_webhook(provider="fake", payload=payload, signature=signature).value


@shared_task(
    autoretry_for=(ProviderError,),
    retry_backoff=_BACKOFF_BASE_SECONDS,
    retry_jitter=True,
    max_retries=5,
)
def verify_webhook(provider: str, payload: dict[str, Any], signature: str) -> str:
    """An IPN whose signature passed: confirm it with the provider (PAY-3) and apply it.

    If the provider stays unreachable through every retry, the reconciliation job (PAY-7)
    still finds the payment later.
    """
    return services.handle_webhook(provider=provider, payload=payload, signature=signature).value


@shared_task(bind=True, max_retries=REFUND_MAX_RETRIES)
def refund_payment(self: Task[Any, Any], payment_id: int, reason: str) -> bool:
    """PAY-8: refund one payment. After the last failed retry the order is flagged for staff."""
    try:
        return services.refund(payment_id=payment_id, reason=reason)
    except NotSupported as exc:
        services.refund_failed(payment_id=payment_id, reason=str(exc))
        return False
    except ProviderError as exc:
        if self.request.retries >= REFUND_MAX_RETRIES:
            logger.error("Giving up refunding payment %s: %s", payment_id, exc)
            services.refund_failed(payment_id=payment_id, reason=str(exc))
            return False
        countdown = _BACKOFF_BASE_SECONDS * 2**self.request.retries
        raise self.retry(exc=exc, countdown=countdown) from exc


@shared_task
def reconcile_payments() -> int:
    """Run by Celery beat every 10 minutes (CELERY_BEAT_SCHEDULE): PAY-7."""
    return services.reconcile_payments()
