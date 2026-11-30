"""Business logic (all writes) for this context.

Other apps call these functions; they never touch this app's models directly.

CRT-1: guests have a session cart, customers a database cart. Both are a CartStore, and one
CartService holds every rule on top of them, so the two can never behave differently:

- CRT-3: a line holds 1 to min(stock, 10). A customer's own add/update outside that range is
  refused with CartError; when the *system* finds a line over the limit (stock fell, guest cart
  merged), it reduces or removes the line and reports a CartWarning instead.
- CRT-4: each line remembers the price when it was added. A price change is reported once, then
  the new price becomes the baseline. Stock is reported only when it falls below the quantity.
- CRT-2: merge_guest_cart() runs on login (see receivers.py).

Warnings are produced by CartService.view(), which also saves the corrected cart, so each
warning is shown exactly once: on the page (or response) that made the correction.
"""

from __future__ import annotations

import enum
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Protocol

from django.contrib.sessions.backends.base import SessionBase
from django.db import transaction
from django.http import HttpRequest
from django.template.loader import render_to_string

from apps.cart.models import Cart, CartItem
from apps.catalog import selectors as catalog_selectors

SESSION_KEY = "cart"
MAX_PER_LINE = 10  # CRT-3


class CartError(Exception):
    """The requested cart change isn't allowed (unknown variant, out of stock, bad quantity)."""


# --------------------------------------------------------------------------- data


@dataclass(frozen=True)
class StoredLine:
    """What a cart remembers about one variant."""

    quantity: int
    added_price_paisa: int | None  # None: unknown (carts saved before Phase 4) → no price warning


class WarningKind(enum.StrEnum):
    UNAVAILABLE = "unavailable"  # product deactivated or variant deleted → line removed
    OUT_OF_STOCK = "out_of_stock"  # stock is 0 → line removed
    REDUCED_TO_STOCK = "reduced_to_stock"  # stock below the quantity → quantity reduced
    REDUCED_TO_LIMIT = "reduced_to_limit"  # over the per-line limit → quantity reduced
    PRICE_CHANGED = "price_changed"


@dataclass(frozen=True)
class CartWarning:
    kind: WarningKind
    product_name: str  # "" when the variant no longer exists
    quantity: int | None = None  # the new quantity, for the REDUCED_* kinds
    old_price_paisa: int | None = None
    new_price_paisa: int | None = None
    variant_label: str = ""  # "Size: M", so two lines of the same product can be told apart

    @property
    def item_name(self) -> str:
        """ "Blue Shirt (Size: M)", or just "Blue Shirt" for a product without options."""
        if self.variant_label:
            return f"{self.product_name} ({self.variant_label})"
        return self.product_name

    @property
    def text(self) -> str:
        """One sentence for the page or a flash message (formats money with the taka filter)."""
        return render_to_string("cart/warning.txt", {"w": self}).strip()


@dataclass(frozen=True)
class CartLine:
    variant_id: int
    sku: str
    product_name: str
    product_slug: str
    unit_price_paisa: int
    quantity: int
    max_quantity: int  # min(stock, 10): the most this line may hold right now
    variant_label: str = ""

    @property
    def line_total_paisa(self) -> int:
        return self.unit_price_paisa * self.quantity


@dataclass(frozen=True)
class CartView:
    lines: list[CartLine]
    warnings: list[CartWarning]

    @property
    def subtotal_paisa(self) -> int:
        return sum(line.line_total_paisa for line in self.lines)

    @property
    def item_count(self) -> int:
        return sum(line.quantity for line in self.lines)


# --------------------------------------------------------------------------- stores


class CartStore(Protocol):
    """Storage only: no rules. load() and save() run inside one transaction per operation."""

    def load(self) -> dict[int, StoredLine]: ...

    def save(self, lines: Mapping[int, StoredLine]) -> None: ...


class SessionCartStore:
    """Guest cart in the session: {"<variant_id>": {"q": quantity, "p": price when added}}."""

    def __init__(self, session: SessionBase) -> None:
        self.session = session

    def load(self) -> dict[int, StoredLine]:
        raw = self.session.get(SESSION_KEY) or {}
        lines: dict[int, StoredLine] = {}
        for key, value in raw.items():
            if isinstance(value, int):  # Phase 1 format: {"<variant_id>": quantity}
                lines[int(key)] = StoredLine(quantity=value, added_price_paisa=None)
            else:
                lines[int(key)] = StoredLine(quantity=value["q"], added_price_paisa=value["p"])
        return lines

    def save(self, lines: Mapping[int, StoredLine]) -> None:
        if not lines:
            self.session.pop(SESSION_KEY, None)
            return
        # Reassign (never mutate in place) so the session is marked modified.
        self.session[SESSION_KEY] = {
            str(vid): {"q": line.quantity, "p": line.added_price_paisa}
            for vid, line in lines.items()
        }


class DbCartStore:
    """Customer cart in the database. load() locks the cart row, so two requests from the same
    customer (two tabs) apply one after the other instead of overwriting each other."""

    def __init__(self, user_id: int) -> None:
        self.user_id = user_id

    def load(self) -> dict[int, StoredLine]:
        cart = Cart.objects.select_for_update().filter(user_id=self.user_id).first()
        if cart is None:
            return {}
        return {
            item.variant_id: StoredLine(item.quantity, item.added_price_paisa)
            for item in cart.items.all()
        }

    def save(self, lines: Mapping[int, StoredLine]) -> None:
        cart = Cart.objects.filter(user_id=self.user_id).first()
        if cart is None:
            if not lines:
                return  # don't create empty carts just because someone looked
            cart, _ = Cart.objects.get_or_create(user_id=self.user_id)
        CartItem.objects.filter(cart=cart).exclude(variant_id__in=list(lines)).delete()
        # One upsert for all lines (Postgres ON CONFLICT on the (cart, variant) constraint).
        CartItem.objects.bulk_create(
            [
                CartItem(
                    cart=cart,
                    variant_id=vid,
                    quantity=line.quantity,
                    added_price_paisa=line.added_price_paisa,
                )
                for vid, line in lines.items()
            ],
            update_conflicts=True,
            unique_fields=["cart", "variant"],
            update_fields=["quantity", "added_price_paisa"],
        )
        cart.save(update_fields=["updated_at"])


# --------------------------------------------------------------------------- rules


def _limit(stock: int) -> int:
    return min(stock, MAX_PER_LINE)


def _unavailable(snap: catalog_selectors.VariantSnapshot | None) -> CartWarning:
    if snap is None:  # the variant was deleted: nothing left to name it by
        return CartWarning(WarningKind.UNAVAILABLE, "")
    return CartWarning(WarningKind.UNAVAILABLE, snap.product_name, variant_label=snap.variant_label)


def _out_of_stock(snap: catalog_selectors.VariantSnapshot) -> CartWarning:
    return CartWarning(
        WarningKind.OUT_OF_STOCK, snap.product_name, variant_label=snap.variant_label
    )


def _normalise(
    stored: Mapping[int, StoredLine],
) -> tuple[dict[int, StoredLine], list[CartLine], list[CartWarning]]:
    """Check every line against the current catalog.

    Returns the corrected stored lines, the display lines (current prices) and the warnings.
    Removes unavailable and out-of-stock lines, reduces quantities over min(stock, 10), and
    moves the price baseline to the current price after reporting a change.
    """
    snapshots = catalog_selectors.variant_snapshots(stored)
    kept: dict[int, StoredLine] = {}
    lines: list[CartLine] = []
    warnings: list[CartWarning] = []
    for vid in sorted(stored):
        line = stored[vid]
        snap = snapshots.get(vid)
        if snap is None or not snap.is_available:
            warnings.append(_unavailable(snap))
            continue
        if snap.stock < 1:
            warnings.append(_out_of_stock(snap))
            continue
        limit = _limit(snap.stock)
        if line.quantity > limit:
            kind = (
                WarningKind.REDUCED_TO_STOCK
                if snap.stock < MAX_PER_LINE
                else WarningKind.REDUCED_TO_LIMIT
            )
            warnings.append(
                CartWarning(
                    kind, snap.product_name, quantity=limit, variant_label=snap.variant_label
                )
            )
            line = replace(line, quantity=limit)
        if line.added_price_paisa is not None and line.added_price_paisa != snap.price_paisa:
            warnings.append(
                CartWarning(
                    WarningKind.PRICE_CHANGED,
                    snap.product_name,
                    old_price_paisa=line.added_price_paisa,
                    new_price_paisa=snap.price_paisa,
                    variant_label=snap.variant_label,
                )
            )
        # Shown once: from now on the current price is the baseline.
        line = replace(line, added_price_paisa=snap.price_paisa)
        kept[vid] = line
        lines.append(
            CartLine(
                variant_id=vid,
                sku=snap.sku,
                product_name=snap.product_name,
                product_slug=snap.product_slug,
                unit_price_paisa=snap.price_paisa,
                quantity=line.quantity,
                max_quantity=limit,
                variant_label=snap.variant_label,
            )
        )
    return kept, lines, warnings


class CartService:
    """The one entry point to a cart, whoever owns it (CRT-1)."""

    def __init__(self, store: CartStore) -> None:
        self.store = store

    @classmethod
    def for_request(cls, request: HttpRequest) -> CartService:
        if request.user.is_authenticated:
            return cls(DbCartStore(request.user.pk))
        return cls(SessionCartStore(request.session))

    def add(self, *, variant_id: int, quantity: int = 1) -> None:
        """Add units of a variant. The line may hold at most min(stock, 10) (CRT-3)."""
        if quantity < 1:
            raise CartError("Quantity must be at least 1.")
        with transaction.atomic():
            lines = self.store.load()
            snap = _available_snapshot(variant_id)
            current = lines.get(variant_id)
            new_quantity = (current.quantity if current else 0) + quantity
            limit = _limit(snap.stock)
            if new_quantity > limit:
                if current:
                    raise CartError(
                        f"You can have at most {limit} of this item "
                        f"(you already have {current.quantity} in your cart)."
                    )
                raise CartError(f"You can add at most {limit} of this item.")
            # A line that's already there keeps its baseline, so a pending price warning
            # still shows on the cart page.
            price = current.added_price_paisa if current else snap.price_paisa
            lines[variant_id] = StoredLine(quantity=new_quantity, added_price_paisa=price)
            self.store.save(lines)

    def add_lines(self, lines: Sequence[tuple[int, int]]) -> list[CartWarning]:
        """Reorder (ORD-7): add (variant_id, quantity) lines at current prices and stock.

        Unlike add(), nothing is refused: a correction the customer didn't ask for is reported
        instead, as on merge (CRT-2). Unavailable or out-of-stock variants are skipped; a line
        that would pass min(stock, 10) is capped. Returns the warnings.
        """
        warnings: list[CartWarning] = []
        with transaction.atomic():
            stored = self.store.load()
            snapshots = catalog_selectors.variant_snapshots(vid for vid, _ in lines)
            for vid, quantity in lines:
                snap = snapshots.get(vid)
                if snap is None or not snap.is_available:
                    warnings.append(_unavailable(snap))
                    continue
                if snap.stock < 1:
                    warnings.append(_out_of_stock(snap))
                    continue
                current = stored.get(vid)
                wanted = (current.quantity if current else 0) + quantity
                limit = _limit(snap.stock)
                if wanted > limit:
                    kind = (
                        WarningKind.REDUCED_TO_STOCK
                        if snap.stock < MAX_PER_LINE
                        else WarningKind.REDUCED_TO_LIMIT
                    )
                    warnings.append(
                        CartWarning(
                            kind,
                            snap.product_name,
                            quantity=limit,
                            variant_label=snap.variant_label,
                        )
                    )
                price = current.added_price_paisa if current else snap.price_paisa
                stored[vid] = StoredLine(quantity=min(wanted, limit), added_price_paisa=price)
            self.store.save(stored)
        return warnings

    def update(self, *, variant_id: int, quantity: int) -> None:
        """Set a line's quantity: 1 to min(stock, 10). Use remove() to take a line out."""
        with transaction.atomic():
            lines = self.store.load()
            current = lines.get(variant_id)
            if current is None:
                raise CartError("This item is not in your cart.")
            snap = _available_snapshot(variant_id)
            limit = _limit(snap.stock)
            if not 1 <= quantity <= limit:
                raise CartError(f"Choose a quantity from 1 to {limit}.")
            lines[variant_id] = replace(current, quantity=quantity)
            self.store.save(lines)

    def remove(self, *, variant_id: int) -> None:
        """Take a line out. Removing a line that isn't there is not an error."""
        with transaction.atomic():
            lines = self.store.load()
            if lines.pop(variant_id, None) is not None:
                self.store.save(lines)

    def view(self) -> CartView:
        """Lines at current prices, plus warnings for anything corrected since the last view.

        Saves the corrections, so each warning is reported once.
        """
        with transaction.atomic():
            stored = self.store.load()
            kept, lines, warnings = _normalise(stored)
            if kept != stored:
                self.store.save(kept)
        return CartView(lines=lines, warnings=warnings)

    def clear(self) -> None:
        with transaction.atomic():
            self.store.load()  # takes the lock
            self.store.save({})


def _available_snapshot(variant_id: int) -> catalog_selectors.VariantSnapshot:
    snap = catalog_selectors.variant_snapshots([variant_id]).get(variant_id)
    if snap is None or not snap.is_available:
        raise CartError("This product is no longer available.")
    if snap.stock < 1:
        raise CartError("This product is out of stock.")
    return snap


def merge_guest_cart(session: SessionBase, *, user_id: int) -> list[CartWarning]:
    """CRT-2: move the guest cart into the customer's cart and empty the guest cart.

    Quantities of the same variant are added together, then the usual rules apply (capped at
    min(stock, 10); out-of-stock or unavailable lines dropped). Returns the warnings so the
    caller can tell the customer what was capped or dropped.
    """
    guest_store = SessionCartStore(session)
    guest = guest_store.load()
    if not guest:
        return []
    customer = CartService(DbCartStore(user_id))
    with transaction.atomic():
        saved = customer.store.load()
        merged = dict(saved)
        for vid, line in guest.items():
            existing = saved.get(vid)
            if existing is None:
                merged[vid] = line
            else:
                # The saved line's baseline is the older one: it's what the customer last saw.
                merged[vid] = replace(existing, quantity=existing.quantity + line.quantity)
        # Quantities may now exceed the limit; _normalise caps them. Done before saving so the
        # database constraint (1 to 10) never sees an over-limit row.
        kept, _lines, warnings = _normalise(merged)
        customer.store.save(kept)
    guest_store.save({})
    return warnings
