"""Order status buttons: who may tap what, delays and cancelling.

WHO CAN TAP WHAT (single source of truth; the role tests check it exhaustively)
  admin (Mom, Aunt): every step the channel allows, including Cancel (reason required)
  cook:  New -> Preparing, Preparing -> Ready, and for WALK-INS Ready -> Served
         (she hands the plate to the helper; founder question 3f-2 may change this).
         Can flag/clear "Delayed". Can never cancel.
  rider: nothing yet. "Picked up" / "Delivered" only make sense for orders assigned
         to that rider; rider assignment comes in week 4. Until then admins tap them.

Guardrails:
  * The channel's allowed steps (also enforced by a DB trigger) AND the role rules
    above must both allow the change.
  * Every tap says which status it expects the order to be in ("from"). If another
    tablet already moved it, the tap is refused (409) instead of skipping a step.
    The order row is locked while it changes, so two taps can't interleave.
  * Cancelling needs a reason; setting "Delayed" needs a reason.
  * Finished orders (completed/cancelled) can't change, not even the delay flag.
  * Every change is written to the audit log (status, delay, reason, who).
"""

from sqlalchemy.orm import Session

from app.modules.audit import service as audit
from app.modules.orders.models import Order, Source, Status, allowed_next
from app.modules.users.models import Role
from app.modules.users.service import Actor, PermissionDeniedError

FINAL = (Status.COMPLETED, Status.CANCELLED)

# (role) -> set of (from, to) steps that role may tap, before channel rules apply.
_COOK_STEPS = {
    (Status.RECEIVED, Status.PREPARING),
    (Status.PREPARING, Status.READY),
}
_COOK_WALK_IN_STEPS = {(Status.READY, Status.COMPLETED)}  # "Served"


class StatusError(ValueError):
    """Message is safe to show to the person tapping."""


class StaleStatusError(StatusError):
    """Someone else changed the order first."""


def role_may_change(role: str, source: str, old: Status, new: Status) -> bool:
    """Role rules only (the channel rules are checked separately)."""
    if role == Role.ADMIN.value:
        return True
    if role == Role.COOK.value:
        if (old, new) in _COOK_STEPS:
            return True
        return source == Source.WALK_IN.value and (old, new) in _COOK_WALK_IN_STEPS
    return False  # riders: after assignment exists (week 4)


def buttons_for(role: str, order: Order) -> list[str]:
    """The next steps this person may tap on this order (what the screen shows)."""
    old = Status(order.status)
    return sorted(
        new.value
        for new in allowed_next(order.source, old)
        if role_may_change(role, order.source, old, new)
    )


def _locked(session: Session, order_id: int) -> Order:
    order = session.get(Order, order_id, with_for_update=True, populate_existing=True)
    if order is None:
        raise LookupError("Order not found")
    return order


def change_status(
    session: Session,
    *,
    actor: Actor,
    order_id: int,
    expected: Status | str,
    new: Status | str,
    reason: str | None = None,
) -> Order:
    order = _locked(session, order_id)
    old = Status(order.status)
    expected, new = Status(expected), Status(new)
    if old != expected:
        raise StaleStatusError(
            f"Order #{order.id} is already '{old.value}' (someone else updated it). Refresh."
        )
    if new not in allowed_next(order.source, old):
        raise StatusError(f"'{old.value}' → '{new.value}' isn't allowed for {order.source} orders")
    if not role_may_change(actor.role, order.source, old, new):
        raise PermissionDeniedError(
            f"Your role can't change orders from '{old.value}' to '{new.value}'"
        )

    clean_reason = (reason or "").strip() or None
    if new == Status.CANCELLED:
        if clean_reason is None or len(clean_reason) < 3:
            raise StatusError("A reason is needed to cancel an order")
        order.cancel_reason = clean_reason[:300]

    order.status = new.value
    session.flush()  # DB trigger re-checks the step and stamps status_changed_at
    audit.record(
        session,
        action="order.cancelled" if new == Status.CANCELLED else "order.status_changed",
        entity_type="order",
        entity_id=order.id,
        actor_user_id=actor.user_id,
        actor_role=actor.role,
        before={"status": old.value},
        after={"status": new.value},
        reason=clean_reason,
    )
    return order


def set_delay(
    session: Session,
    *,
    actor: Actor,
    order_id: int,
    delayed: bool,
    reason: str | None = None,
) -> Order:
    if actor.role not in (Role.ADMIN.value, Role.COOK.value):
        raise PermissionDeniedError("Only Mom, Aunt or the cook can flag delays")
    order = _locked(session, order_id)
    if Status(order.status) in FINAL:
        raise StatusError(f"Order #{order.id} is {order.status}; it can't be flagged")
    clean_reason = (reason or "").strip() or None
    if delayed and (clean_reason is None or len(clean_reason) < 3):
        raise StatusError("Say why it's delayed (e.g. 'gas ran out', 'rush')")
    if order.is_delayed == delayed and (not delayed or order.delay_reason == clean_reason):
        return order  # nothing changed, nothing recorded

    before = {"is_delayed": order.is_delayed, "delay_reason": order.delay_reason}
    order.is_delayed = delayed
    order.delay_reason = clean_reason[:300] if delayed and clean_reason else None
    session.flush()
    audit.record(
        session,
        action="order.delay_flagged" if delayed else "order.delay_cleared",
        entity_type="order",
        entity_id=order.id,
        actor_user_id=actor.user_id,
        actor_role=actor.role,
        before=before,
        after={"is_delayed": order.is_delayed, "delay_reason": order.delay_reason},
        reason=clean_reason,
    )
    return order
