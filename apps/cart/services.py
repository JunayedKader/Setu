"""Business logic (all writes) for this context.

Other apps call these functions; they never touch this app's models directly.

Phase 1 walking skeleton: a minimal session cart. Phase 4 replaces this with a CartService
that covers both session and database carts, merge on login and the CRT-4 warnings.
"""

from dataclasses import dataclass

from django.contrib.sessions.backends.base import SessionBase

from apps.catalog import selectors as catalog_selectors

SESSION_KEY = "cart"
MAX_PER_LINE = 10  # CRT-3


class CartError(Exception):
    """The requested cart change isn't allowed (unknown variant, out of stock, bad quantity)."""


@dataclass(frozen=True)
class CartLine:
    variant_id: int
    sku: str
    product_name: str
    unit_price_paisa: int
    quantity: int

    @property
    def line_total_paisa(self) -> int:
        return self.unit_price_paisa * self.quantity


def _raw(session: SessionBase) -> dict[str, int]:
    # Session data is JSON, so keys are strings.
    raw: dict[str, int] = session.get(SESSION_KEY, {})
    return raw


def add(session: SessionBase, *, variant_id: int, quantity: int = 1) -> None:
    """Add units of a variant. The line total is capped at min(stock, 10) (CRT-3)."""
    if quantity < 1:
        raise CartError("Quantity must be at least 1.")
    snapshot = catalog_selectors.variant_snapshots([variant_id]).get(variant_id)
    if snapshot is None or not snapshot.is_available:
        raise CartError("This product is not available.")
    if snapshot.stock < 1:
        raise CartError("This product is out of stock.")
    cart = _raw(session)
    new_quantity = cart.get(str(variant_id), 0) + quantity
    if new_quantity > min(snapshot.stock, MAX_PER_LINE):
        raise CartError(f"You can add at most {min(snapshot.stock, MAX_PER_LINE)} of this item.")
    cart[str(variant_id)] = new_quantity
    session[SESSION_KEY] = cart  # reassign so the session is marked modified


def lines(session: SessionBase) -> list[CartLine]:
    """Current cart lines at current prices. Lines whose variant has gone are dropped."""
    cart = _raw(session)
    snapshots = catalog_selectors.variant_snapshots(int(k) for k in cart)
    return [
        CartLine(
            variant_id=s.id,
            sku=s.sku,
            product_name=s.product_name,
            unit_price_paisa=s.price_paisa,
            quantity=cart[str(s.id)],
        )
        for s in sorted(snapshots.values(), key=lambda s: s.id)
    ]


def clear(session: SessionBase) -> None:
    session.pop(SESSION_KEY, None)
