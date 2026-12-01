"""Staff actions (ADM-2) and the staff action log (ADM-4).

This app holds no business rules: each action calls the orders or payments service that owns
the rule (ORD-5 transitions, refunds, notes) and, in the same transaction, writes a StaffAction
row. If the service refuses (InvalidTransition, ReturnWindowClosed), nothing is changed and
nothing is logged.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from django.db import transaction

from apps.orders import selectors as orders_selectors
from apps.orders import services as orders_services
from apps.payments import services as payments_services
from apps.staff.models import StaffAction

S = orders_selectors.OrderStatus
ORDER = "orders.order"


@dataclass(frozen=True)
class Who:
    """The staff member acting: their account ID and email (the email goes into the history)."""

    id: int | None
    email: str


class NothingToDo(Exception):
    """The order is already where this action would take it (e.g. two staff clicked at once)."""


# ---------------------------------------------------------------------------- action log
def _json_safe(value: Any) -> Any:
    # Admin change messages can hold lazy translation strings; store plain JSON.
    return json.loads(json.dumps(value, default=str))


def log_action(
    *,
    who: Who,
    action: str,
    object_type: str,
    object_id: object,
    object_repr: str,
    detail: dict[str, Any] | None = None,
) -> StaffAction:
    """ADM-4. Call inside the transaction that does the action, so they commit together."""
    return StaffAction.objects.create(
        actor_id=who.id,
        actor_email=who.email,
        action=action,
        object_type=object_type,
        object_id=str(object_id),
        object_repr=object_repr[:200],
        detail=_json_safe(detail or {}),
    )


# ---------------------------------------------------------------------------- transitions
Run = Callable[[int, str, str], object]  # (order_id, actor email, reason) -> service result


@dataclass(frozen=True)
class Transition:
    key: str  # URL segment and log action ("order.<key>")
    to_status: str
    label: str  # button
    done: str  # success message
    run: Run
    needs_reason: bool = False  # cancel and refund email the customer and move money
    danger: bool = False


def _confirm(order_id: int, actor: str, reason: str) -> object:
    return orders_services.confirm_cod(order_id=order_id, actor=actor)


def _pack(order_id: int, actor: str, reason: str) -> object:
    return orders_services.pack_order(order_id=order_id, actor=actor)


def _ship(order_id: int, actor: str, reason: str) -> object:
    return orders_services.ship_order(order_id=order_id, actor=actor)


def _deliver(order_id: int, actor: str, reason: str) -> object:
    # payments orchestrates delivery: a COD order's cash is recorded as collected.
    return payments_services.deliver_order(order_id=order_id, actor=actor)


def _cancel(order_id: int, actor: str, reason: str) -> object:
    # Stock goes back on sale; a paid online order is refunded in a Celery task (PAY-8).
    return payments_services.cancel_order(order_id=order_id, actor=actor, reason=reason, by="staff")


def _refund(order_id: int, actor: str, reason: str) -> object:
    # ORD-9; returned goods aren't restocked automatically (staff use a stock adjustment).
    return payments_services.refund_return(order_id=order_id, actor=actor, reason=reason)


# In the order the buttons appear. Which ones an order gets comes from ORD-5 (can_transition).
TRANSITIONS: dict[str, Transition] = {
    t.key: t
    for t in (
        Transition("confirm", S.CONFIRMED, "Confirm COD order", "Order confirmed.", _confirm),
        Transition("pack", S.PACKED, "Mark packed", "Marked packed.", _pack),
        Transition(
            "ship", S.SHIPPED, "Mark shipped", "Marked shipped; the customer is emailed.", _ship
        ),
        Transition("deliver", S.DELIVERED, "Mark delivered", "Marked delivered.", _deliver),
        Transition(
            "refund",
            S.REFUNDED,
            "Refund return",
            "Refunded. Returned goods aren't restocked: add them back with a stock adjustment.",
            _refund,
            needs_reason=True,
            danger=True,
        ),
        Transition(
            "cancel",
            S.CANCELLED,
            "Cancel order",
            "Cancelled. Stock is back on sale; a paid order is being refunded.",
            _cancel,
            needs_reason=True,
            danger=True,
        ),
    )
}


def transitions_for(*, status: str, return_window_open: bool) -> list[Transition]:
    """The staff actions ORD-5 allows from `status`. A refund only within the return window."""
    return [
        t
        for t in TRANSITIONS.values()
        if orders_services.can_transition(status, t.to_status)
        and (t.key != "refund" or return_window_open)
    ]


def perform(*, key: str, order_id: int, order_number: str, who: Who, reason: str = "") -> None:
    """Run one transition and log it. Raises orders_services.InvalidTransition (incl.
    ReturnWindowClosed) or NothingToDo with nothing changed."""
    transition = TRANSITIONS[key]
    reason = reason.strip()
    if transition.needs_reason and not reason:
        raise ValueError(f"{key} needs a reason")
    with transaction.atomic():
        if transition.run(order_id, who.email, reason) is False:
            raise NothingToDo(key)
        detail: dict[str, Any] = {"to": transition.to_status}
        if reason:
            detail["reason"] = reason
        log_action(
            who=who,
            action=f"order.{key}",
            object_type=ORDER,
            object_id=order_id,
            object_repr=order_number,
            detail=detail,
        )


# ---------------------------------------------------------------------------- notes, review
def add_note(*, order_id: int, order_number: str, who: Who, text: str) -> None:
    with transaction.atomic():
        note = orders_services.add_note(order_id=order_id, author=who.email, text=text)
        log_action(
            who=who,
            action="order.note",
            object_type=ORDER,
            object_id=order_id,
            object_repr=order_number,
            detail={"note_id": note.pk},
        )


def resolve_review(*, order_id: int, order_number: str, who: Who, note: str) -> None:
    """Clear the order's review flag with a note saying what was done. Money problems behind
    the flag (a mismatched payment) are settled outside the app for now (owner decision)."""
    with transaction.atomic():
        if not orders_services.resolve_review(order_id=order_id, actor=who.email, note=note):
            raise NothingToDo("resolve_review")
        log_action(
            who=who,
            action="order.resolve_review",
            object_type=ORDER,
            object_id=order_id,
            object_repr=order_number,
            detail={"note": note.strip()},
        )


# ---------------------------------------------------------------------------- admin
def log_admin(*, who: Who, action: str, obj: Any, message: Any = None) -> None:
    """Called by config.admin.LoggedModelAdmin for every admin add, change and delete."""
    if getattr(obj, "pk", None) is None:
        return  # nothing was saved (e.g. a stock adjustment the service refused)
    meta = obj._meta
    log_action(
        who=who,
        action=f"admin.{action}",
        object_type=f"{meta.app_label}.{meta.model_name}",
        object_id=obj.pk,
        object_repr=str(obj),
        detail={"message": message} if message else {},
    )
