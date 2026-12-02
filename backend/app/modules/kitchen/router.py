"""Kitchen screen API (admin + cook). Never includes prices, totals or customer names."""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import get_db
from app.modules.auth.deps import require_roles
from app.modules.kitchen import service
from app.modules.orders import service as orders_service
from app.modules.orders import status as order_status
from app.modules.orders.models import status_label
from app.modules.users.models import Role, User

router = APIRouter(prefix="/kitchen", tags=["kitchen"])
KitchenUser = Annotated[User, Depends(require_roles(Role.ADMIN, Role.COOK))]
DB = Annotated[Session, Depends(get_db)]

SOURCE_LABELS = {
    "swiggy": "Swiggy",
    "zomato": "Zomato",
    "subscription": "Subscription",
    "walk_in": "Walk-in",
}


class TicketLine(BaseModel):
    item_name: str
    quantity: int


class Ticket(BaseModel):
    """One card on the kitchen screen. No prices, totals or customer names, on purpose."""

    id: int
    source: str
    source_label: str
    external_order_id: str | None  # to match the Swiggy/Zomato packet
    status: str
    status_label: str
    is_delayed: bool
    delay_reason: str | None
    due_at: datetime
    notes: str | None  # cooking instructions; plain text, never treated as commands
    items: list[TicketLine]
    cook_minutes: int
    remaining_cook_minutes: int
    spare_minutes: int
    urgency: str  # late | at_risk | ok | waiting
    buttons: list[str]


class KitchenQueue(BaseModel):
    generated_at: datetime
    at_risk_minutes: int
    counts: dict[str, int]
    tickets: list[Ticket]


@router.get("/queue", response_model=KitchenQueue)
def kitchen_queue(user: KitchenUser, db: DB) -> KitchenQueue:
    now = datetime.now(UTC)
    tickets = service.build_queue(orders_service.list_orders(db, open_only=True), now=now)
    out = [
        Ticket(
            id=t.order.id,
            source=t.order.source,
            source_label=SOURCE_LABELS.get(t.order.source, t.order.source),
            external_order_id=t.order.external_order_id,
            status=t.order.status,
            status_label=status_label(t.order.source, t.order.status),
            is_delayed=t.order.is_delayed,
            delay_reason=t.order.delay_reason,
            due_at=t.order.due_at,
            notes=t.order.notes,
            items=[TicketLine(item_name=i.item_name, quantity=i.quantity) for i in t.order.items],
            cook_minutes=t.timing.cook_minutes,
            remaining_cook_minutes=t.timing.remaining_cook_minutes,
            spare_minutes=t.timing.spare_minutes,
            urgency=t.timing.urgency,
            buttons=order_status.buttons_for(user.role, t.order),
        )
        for t in tickets
    ]
    counts = {
        u: sum(1 for t in out if t.urgency == u) for u in ("late", "at_risk", "ok", "waiting")
    }
    return KitchenQueue(
        generated_at=now,
        at_risk_minutes=get_settings().kitchen_at_risk_minutes,
        counts=counts,
        tickets=out,
    )
