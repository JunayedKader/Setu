"""Read queries for this context.

Other apps read through these functions; they never touch this app's models directly.
"""

from datetime import datetime

from apps.inventory.models import StockAdjustment, StockReservation


def expired_order_ids(now: datetime) -> list[int]:
    """Orders holding an active reservation whose time ran out (INV-2, INV-5), oldest first.

    Uses the (status, expires_at) index.
    """
    return list(
        StockReservation.objects.filter(status=StockReservation.Status.ACTIVE, expires_at__lte=now)
        .order_by("order_id")
        .values_list("order_id", flat=True)
        .distinct()
    )


def reservation_expired(*, order_id: int, now: datetime) -> bool:
    """True if the order still holds an active reservation whose time ran out."""
    return StockReservation.objects.filter(
        order_id=order_id, status=StockReservation.Status.ACTIVE, expires_at__lte=now
    ).exists()


def adjustment_count(variant_ids: list[int]) -> int:
    return StockAdjustment.objects.filter(variant_id__in=variant_ids).count()


ADJUSTMENTS_SHOWN = 20


def recent_adjustments(variant_id: int, limit: int = ADJUSTMENTS_SHOWN) -> list[StockAdjustment]:
    """INV-4: the latest stock adjustments of one variant, newest first (for the staff pages)."""
    return list(
        StockAdjustment.objects.filter(variant_id=variant_id).order_by("-created_at", "-pk")[:limit]
    )
