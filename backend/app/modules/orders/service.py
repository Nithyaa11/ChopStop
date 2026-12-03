"""Creating and reading orders.

Every order, whether typed in today or arriving from an integration partner later,
goes through create_order(), so every channel gets exactly the same checks.

Guardrails:
  * Prices come ONLY from the menu (channel price), never from the request, so nobody
    can enter a wrong price by mistake or on purpose. Line totals and the order total
    are calculated here; the database checks them again at commit.
  * Switched-off (sold out) dishes can't be ordered.
  * Swiggy/Zomato orders need their platform order number, and the same one can't be
    entered twice (checked here, and by a unique constraint in the database).
  * Due time must be sensible (not long past, not more than 7 days ahead).
  * Customer name and notes are kept OUT of the audit log: the audit log can never be
    deleted, so it must not hold personal details forever.
  * Only admins create orders for now (Mom, Aunt).
"""

from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.modules.audit import service as audit
from app.modules.menu.models import MenuItem
from app.modules.orders.models import (
    MAX_ORDER_TOTAL_PAISE,
    MAX_QUANTITY,
    PLATFORM_SOURCES,
    Order,
    OrderItem,
    Source,
    Status,
)
from app.modules.users.models import Role
from app.modules.users.service import Actor, PermissionDeniedError

MAX_LINES = 30
DUE_PAST_GRACE = timedelta(minutes=10)
DUE_MAX_AHEAD = timedelta(days=7)
OPEN_STATUSES = (Status.RECEIVED, Status.PREPARING, Status.READY, Status.OUT_FOR_DELIVERY)


class OrderError(ValueError):
    """Message is safe to show to the person making the request."""


class DuplicateOrderError(OrderError):
    def __init__(self, source: str, external_id: str, existing_id: int | None) -> None:
        self.existing_id = existing_id
        where = f" (order #{existing_id})" if existing_id else ""
        super().__init__(
            f"{source.capitalize()} order {external_id} is already in the system{where}"
        )


@dataclass(frozen=True)
class Line:
    menu_item_id: int
    quantity: int


def _now() -> datetime:
    return datetime.now(UTC)


def _find_existing(session: Session, source: str, external_id: str) -> int | None:
    return session.scalar(
        select(Order.id).where(Order.source == source, Order.external_order_id == external_id)
    )


def create_order(
    session: Session,
    *,
    actor: Actor,
    source: Source | str,
    lines: list[Line],
    due_at: datetime,
    external_order_id: str | None = None,
    customer_name: str | None = None,
    notes: str | None = None,
) -> Order:
    if actor.role != Role.ADMIN.value or actor.user_id is None:
        raise PermissionDeniedError("Only Mom or Aunt (admins) can enter orders")
    src = Source(source)

    # --- platform order number ---
    ext = (external_order_id or "").strip() or None
    if ext is not None and len(ext) > 64:
        raise OrderError("Order number is too long (max 64 characters)")
    if src in PLATFORM_SOURCES and ext is None:
        raise OrderError(
            f"{src.value.capitalize()} orders need the {src.value.capitalize()} order number"
        )
    if ext is not None:
        existing = _find_existing(session, src.value, ext)
        if existing is not None:
            raise DuplicateOrderError(src.value, ext, existing)

    # --- due time ---
    if due_at.tzinfo is None:
        raise OrderError("Due time must include a timezone")
    now = _now()
    if due_at < now - DUE_PAST_GRACE:
        raise OrderError("Due time is in the past")
    if due_at > now + DUE_MAX_AHEAD:
        raise OrderError("Due time is more than 7 days ahead")

    # --- lines: merge repeats of the same dish, then check limits ---
    if not lines:
        raise OrderError("An order needs at least one dish")
    if len(lines) > MAX_LINES:
        raise OrderError(f"Too many lines (max {MAX_LINES})")
    quantities: Counter[int] = Counter()
    for line in lines:
        if line.quantity < 1:
            raise OrderError("Quantity must be at least 1")
        quantities[line.menu_item_id] += line.quantity
    for item_id, qty in quantities.items():
        if qty > MAX_QUANTITY:
            raise OrderError(f"Max {MAX_QUANTITY} of one dish per order (dish {item_id}: {qty})")

    menu = {m.id: m for m in session.scalars(select(MenuItem).where(MenuItem.id.in_(quantities)))}
    missing = sorted(set(quantities) - set(menu))
    if missing:
        raise OrderError(f"Unknown dish id(s): {missing}")
    sold_out = sorted(menu[i].name for i in quantities if not menu[i].is_active)
    if sold_out:
        raise OrderError(f"Switched off (sold out): {', '.join(sold_out)}")

    # --- money: prices from the menu only ---
    order_lines = []
    for item_id, qty in quantities.items():
        dish = menu[item_id]
        unit = dish.price_for(src.value)
        order_lines.append(
            OrderItem(
                menu_item_id=dish.id,
                item_name=dish.name,
                unit_price_paise=unit,
                prep_minutes=dish.prep_minutes,
                quantity=qty,
                line_total_paise=unit * qty,
            )
        )
    total = sum(line.line_total_paise for line in order_lines)
    if total > MAX_ORDER_TOTAL_PAISE:
        raise OrderError(f"Order total ₹{total / 100:,.2f} is above the ₹1,00,000 safety limit")

    order = Order(
        source=src.value,
        external_order_id=ext,
        due_at=due_at,
        total_paise=total,
        customer_name=(customer_name or "").strip() or None,
        notes=(notes or "").strip() or None,
        created_by_user_id=actor.user_id,
    )
    try:
        with session.begin_nested():  # a race on the same order number fails cleanly
            session.add(order)
            session.flush()
            for line in order_lines:
                line.order_id = order.id
                session.add(line)
            session.flush()
    except IntegrityError as exc:
        if ext is not None and "uq_orders_source_external_id" in str(exc.orig):
            raise DuplicateOrderError(
                src.value, ext, _find_existing(session, src.value, ext)
            ) from None
        raise

    audit.record(
        session,
        action="order.created",
        entity_type="order",
        entity_id=order.id,
        actor_user_id=actor.user_id,
        actor_role=actor.role,
        # No customer name or notes here: the audit log is permanent
        after={
            "source": src.value,
            "external_order_id": ext,
            "total_paise": total,
            "lines": [{"menu_item_id": li.menu_item_id, "qty": li.quantity} for li in order_lines],
            "due_at": due_at.isoformat(),
        },
    )
    session.flush()
    session.refresh(order)
    return order


def list_orders(session: Session, *, open_only: bool = True, limit: int = 200) -> list[Order]:
    """Open orders are NEVER cut off (the kitchen must see every one, even on a
    crazy day); the limit only applies when listing all orders including history."""
    query = select(Order).order_by(Order.due_at, Order.id)
    if open_only:
        query = query.where(Order.status.in_([s.value for s in OPEN_STATUSES]))
    else:
        query = query.limit(limit)
    return list(session.scalars(query))


# ---------------- business day ("completed today") ----------------


def business_day_window(day: date, *, tz_name: str, start_hour: int) -> tuple[datetime, datetime]:
    """[start, end) in UTC of a business day in the kitchen's local time."""
    tz = ZoneInfo(tz_name)
    start_local = datetime.combine(day, time(hour=start_hour), tzinfo=tz)
    end_local = datetime.combine(day + timedelta(days=1), time(hour=start_hour), tzinfo=tz)
    return start_local.astimezone(UTC), end_local.astimezone(UTC)


def business_date_of(moment: datetime, *, tz_name: str, start_hour: int) -> date:
    """Which business day a moment belongs to (e.g. 00:30 belongs to yesterday if the
    day starts at 06:00)."""
    local = moment.astimezone(ZoneInfo(tz_name))
    return (local - timedelta(hours=start_hour)).date()


def list_finished(session: Session, *, day: date) -> dict[str, list[Order]]:
    """Orders completed or cancelled during one business day, newest first."""
    settings = get_settings()
    start, end = business_day_window(
        day, tz_name=settings.business_timezone, start_hour=settings.business_day_start_hour
    )
    rows = session.scalars(
        select(Order)
        .where(
            Order.status.in_([Status.COMPLETED.value, Status.CANCELLED.value]),
            Order.status_changed_at >= start,
            Order.status_changed_at < end,
        )
        .order_by(Order.status_changed_at.desc(), Order.id.desc())
    )
    out: dict[str, list[Order]] = {"completed": [], "cancelled": []}
    for order in rows:
        out[order.status].append(order)
    return out
