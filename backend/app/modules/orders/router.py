"""Orders API.

Admins (Mom, Aunt) enter and view full orders (with money).
Status buttons and the delay flag are used by admins and the cook; their responses
never include prices or totals. The cook's kitchen list comes on Day 11."""

from datetime import UTC, date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import get_db
from app.modules.auth.deps import actor_of, require_roles
from app.modules.live import hub as live
from app.modules.orders import service
from app.modules.orders import status as order_status
from app.modules.orders.models import (
    MAX_QUANTITY,
    Order,
    Source,
    Status,
    allowed_next,
    status_label,
)
from app.modules.users.models import Role, User
from app.modules.users.service import PermissionDeniedError

router = APIRouter(prefix="/orders", tags=["orders"])
AdminUser = Annotated[User, Depends(require_roles(Role.ADMIN))]
KitchenUser = Annotated[User, Depends(require_roles(Role.ADMIN, Role.COOK))]
DB = Annotated[Session, Depends(get_db)]


class OrderLineIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    menu_item_id: int = Field(gt=0)
    quantity: int = Field(ge=1, le=MAX_QUANTITY)


class OrderCreateIn(BaseModel):
    """No prices here on purpose: prices always come from the menu."""

    model_config = ConfigDict(extra="forbid")

    source: Source
    external_order_id: str | None = Field(
        default=None, max_length=64, description="Swiggy/Zomato order number (required for those)"
    )
    due_at: AwareDatetime = Field(description="When it must be ready, with timezone")
    customer_name: str | None = Field(default=None, max_length=80)
    notes: str | None = Field(default=None, max_length=500)
    items: list[OrderLineIn] = Field(min_length=1, max_length=service.MAX_LINES)


class OrderItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    menu_item_id: int
    item_name: str
    quantity: int
    unit_price_paise: int
    line_total_paise: int
    prep_minutes: int


def label_for(order: Order) -> str:
    return status_label(order.source, order.status)


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source: str
    external_order_id: str | None
    status: str
    status_label: str
    next_statuses: list[str]
    is_delayed: bool
    delay_reason: str | None
    cancel_reason: str | None
    due_at: datetime
    total_paise: int
    customer_name: str | None
    notes: str | None
    created_at: datetime
    items: list[OrderItemOut]

    @classmethod
    def of(cls, order: Order) -> "OrderOut":
        label = label_for(order)
        data = {
            **{f: getattr(order, f) for f in cls.model_fields if hasattr(order, f)},
            "status_label": label,
            "next_statuses": sorted(s.value for s in allowed_next(order.source, order.status)),
            "items": [OrderItemOut.model_validate(i) for i in order.items],
        }
        return cls.model_validate(data)


@router.post("", response_model=OrderOut, status_code=status.HTTP_201_CREATED)
def create_order(body: OrderCreateIn, admin: AdminUser, db: DB) -> OrderOut:
    try:
        order = service.create_order(
            db,
            actor=actor_of(admin),
            source=body.source,
            external_order_id=body.external_order_id,
            due_at=body.due_at,
            customer_name=body.customer_name,
            notes=body.notes,
            lines=[service.Line(i.menu_item_id, i.quantity) for i in body.items],
        )
    except service.DuplicateOrderError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    except PermissionDeniedError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from None
    except service.OrderError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    db.commit()
    live.order_changed(order.id, order.status, order.is_delayed, "created")
    return OrderOut.of(order)


@router.get("", response_model=list[OrderOut])
def list_orders(_: AdminUser, db: DB, open_only: bool = True) -> list[OrderOut]:
    return [OrderOut.of(o) for o in service.list_orders(db, open_only=open_only)]


class FinishedOrders(BaseModel):
    day: date
    starts_at: datetime
    ends_at: datetime
    counts: dict[str, int]
    completed: list[OrderOut]
    cancelled: list[OrderOut]


@router.get("/finished", response_model=FinishedOrders)
def finished_orders(_: AdminUser, db: DB, day: date | None = None) -> FinishedOrders:
    """For the collapsible "Completed today" / "Cancelled today" boxes.
    `day` is a business day in the kitchen's local time (default: today)."""
    settings = get_settings()
    tz, start_hour = settings.business_timezone, settings.business_day_start_hour
    the_day = day or service.business_date_of(datetime.now(UTC), tz_name=tz, start_hour=start_hour)
    start, end = service.business_day_window(the_day, tz_name=tz, start_hour=start_hour)
    found = service.list_finished(db, day=the_day)
    return FinishedOrders(
        day=the_day,
        starts_at=start,
        ends_at=end,
        counts={k: len(v) for k, v in found.items()},
        completed=[OrderOut.of(o) for o in found["completed"]],
        cancelled=[OrderOut.of(o) for o in found["cancelled"]],
    )


@router.get("/{order_id}", response_model=OrderOut)
def get_order(order_id: int, _: AdminUser, db: DB) -> OrderOut:
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Order not found")
    return OrderOut.of(order)


# ---------------- status buttons & delay (admin + cook) ----------------


class StatusChangeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    from_status: Status = Field(description="What the screen showed. Refused if it changed.")
    to_status: Status
    reason: str | None = Field(default=None, max_length=300, description="Required to cancel")


class DelayIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_delayed: bool
    reason: str | None = Field(default=None, max_length=300, description="Required when delayed")


class OrderStatusOut(BaseModel):
    """Small on purpose: no prices, totals or customer details (the cook sees this)."""

    id: int
    status: str
    status_label: str
    is_delayed: bool
    delay_reason: str | None
    buttons: list[str]


def _status_out(order: Order, role: str) -> OrderStatusOut:
    return OrderStatusOut(
        id=order.id,
        status=order.status,
        status_label=label_for(order),
        is_delayed=order.is_delayed,
        delay_reason=order.delay_reason,
        buttons=order_status.buttons_for(role, order),
    )


def _status_error(db: Session, exc: Exception) -> HTTPException:
    db.rollback()
    if isinstance(exc, LookupError):
        return HTTPException(status.HTTP_404_NOT_FOUND, "Order not found")
    if isinstance(exc, order_status.StaleStatusError):
        return HTTPException(status.HTTP_409_CONFLICT, str(exc))
    if isinstance(exc, PermissionDeniedError):
        return HTTPException(status.HTTP_403_FORBIDDEN, str(exc))
    return HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))


@router.post("/{order_id}/status", response_model=OrderStatusOut)
def change_status(order_id: int, body: StatusChangeIn, user: KitchenUser, db: DB) -> OrderStatusOut:
    try:
        order = order_status.change_status(
            db,
            actor=actor_of(user),
            order_id=order_id,
            expected=body.from_status,
            new=body.to_status,
            reason=body.reason,
        )
    except (LookupError, order_status.StatusError, PermissionDeniedError) as exc:
        raise _status_error(db, exc) from None
    db.commit()
    live.order_changed(order.id, order.status, order.is_delayed, "status")
    return _status_out(order, user.role)


@router.post("/{order_id}/delay", response_model=OrderStatusOut)
def set_delay(order_id: int, body: DelayIn, user: KitchenUser, db: DB) -> OrderStatusOut:
    try:
        order = order_status.set_delay(
            db, actor=actor_of(user), order_id=order_id, delayed=body.is_delayed, reason=body.reason
        )
    except (LookupError, order_status.StatusError, PermissionDeniedError) as exc:
        raise _status_error(db, exc) from None
    db.commit()
    live.order_changed(order.id, order.status, order.is_delayed, "delay")
    return _status_out(order, user.role)
