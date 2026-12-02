"""Kitchen queue: what to cook next, most urgent first.

    spare time = due time - now - remaining cooking time

  * Cooking time of an order = its slowest dish (dishes cook side by side).
    Later this is learned from real kitchen data instead of the menu's guess.
  * Once an order is "preparing", the minutes already spent cooking are subtracted.
  * urgency: "late"    -> due time passed, or no spare time left
             "at_risk" -> less spare time than settings.kitchen_at_risk_minutes
             "ok"      -> otherwise
    "ready" orders are cooked, so they're shown separately (waiting for pickup /
    serving) and never flagged for cooking time.

Guardrails:
  * The queue never contains prices, totals or customer names (the cook sees it).
  * Reads orders through the orders service (modules don't read each other's tables).
  * Pure timing function with an injectable clock, so the maths is tested exactly.
"""

import math
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from app.core.config import get_settings
from app.modules.orders.models import Order, Status

Urgency = Literal["late", "at_risk", "ok", "waiting"]
KITCHEN_STATUSES = (Status.RECEIVED, Status.PREPARING, Status.READY)


@dataclass(frozen=True)
class Timing:
    cook_minutes: int
    remaining_cook_minutes: int
    spare_minutes: int
    urgency: Urgency


def cook_minutes(order: Order) -> int:
    return max((line.prep_minutes for line in order.items), default=0)


def timing(
    *,
    due_at: datetime,
    now: datetime,
    cook: int,
    status: str,
    preparing_since: datetime | None,
    at_risk_minutes: int,
) -> Timing:
    if due_at.tzinfo is None or now.tzinfo is None:
        raise ValueError("timing needs timezone-aware datetimes")
    if status == Status.READY:
        remaining = 0
    elif status == Status.PREPARING and preparing_since is not None:
        cooked = (now - preparing_since).total_seconds() / 60
        remaining = max(0, math.ceil(cook - cooked))
    else:
        remaining = cook
    # floor: 4.9 spare minutes counts as 4 (err on the side of urgency)
    spare = math.floor((due_at - now).total_seconds() / 60) - remaining

    if status == Status.READY:
        urgency: Urgency = "waiting"
    elif spare < 0 or due_at <= now:
        urgency = "late"
    elif spare < at_risk_minutes:
        urgency = "at_risk"
    else:
        urgency = "ok"
    return Timing(cook, remaining, spare, urgency)


@dataclass(frozen=True)
class Ticket:
    order: Order
    timing: Timing


_URGENCY_RANK = {"late": 0, "at_risk": 1, "ok": 2, "waiting": 3}


def build_queue(orders: list[Order], *, now: datetime | None = None) -> list[Ticket]:
    """Orders the kitchen should see, most urgent first. Ready orders go last."""
    now = now or datetime.now(UTC)
    at_risk = get_settings().kitchen_at_risk_minutes
    tickets = [
        Ticket(
            order=o,
            timing=timing(
                due_at=o.due_at,
                now=now,
                cook=cook_minutes(o),
                status=o.status,
                preparing_since=o.status_changed_at if o.status == Status.PREPARING else None,
                at_risk_minutes=at_risk,
            ),
        )
        for o in orders
        if o.status in {s.value for s in KITCHEN_STATUSES}
    ]
    tickets.sort(
        key=lambda t: (
            _URGENCY_RANK[t.timing.urgency],
            t.timing.spare_minutes,
            t.order.due_at,
            t.order.id,
        )
    )
    return tickets
