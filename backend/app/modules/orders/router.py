"""Orders API. For now: admins (Mom, Aunt) enter and view orders.
The cook's kitchen view and status buttons come on Days 10-11."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.modules.auth.deps import actor_of, require_roles
from app.modules.orders import service
from app.modules.orders.models import (
    MAX_QUANTITY,
    STATUS_LABELS,
    Order,
    Source,
    Status,
    allowed_next,
)
from app.modules.users.models import Role, User
from app.modules.users.service import PermissionDeniedError

router = APIRouter(prefix="/orders", tags=["orders"])
AdminUser = Annotated[User, Depends(require_roles(Role.ADMIN))]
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
        label = STATUS_LABELS[Status(order.status)]
        if order.status == Status.COMPLETED:
            label = "Served" if order.source == Source.WALK_IN else "Delivered"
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
    return OrderOut.of(order)


@router.get("", response_model=list[OrderOut])
def list_orders(_: AdminUser, db: DB, open_only: bool = True) -> list[OrderOut]:
    return [OrderOut.of(o) for o in service.list_orders(db, open_only=open_only)]


@router.get("/{order_id}", response_model=OrderOut)
def get_order(order_id: int, _: AdminUser, db: DB) -> OrderOut:
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Order not found")
    return OrderOut.of(order)
