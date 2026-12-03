"""Menu API. Admin only (Mom, Aunt). The cook never sees prices."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.modules.auth.deps import actor_of, require_roles
from app.modules.live import hub as live
from app.modules.menu import service
from app.modules.menu.models import MAX_ITEM_PRICE_PAISE, MenuItem
from app.modules.users.models import Role, User
from app.modules.users.service import PermissionDeniedError

router = APIRouter(prefix="/menu", tags=["menu (admin only)"])
AdminUser = Annotated[User, Depends(require_roles(Role.ADMIN))]
DB = Annotated[Session, Depends(get_db)]

Price = Annotated[
    int, Field(ge=0, le=MAX_ITEM_PRICE_PAISE, description="Whole paise (₹249 = 24900)")
]


class MenuItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    price_paise: int
    swiggy_price_paise: int | None
    zomato_price_paise: int | None
    prep_minutes: int
    is_active: bool


class MenuItemCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    price_paise: Price
    swiggy_price_paise: Price | None = None
    zomato_price_paise: Price | None = None
    prep_minutes: int = Field(ge=1, le=180)


class MenuItemUpdateIn(BaseModel):
    """Send only what changes. Send null for a platform price to go back to the walk-in price."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=80)
    price_paise: Price | None = None
    swiggy_price_paise: Price | None = None
    zomato_price_paise: Price | None = None
    prep_minutes: int | None = Field(default=None, ge=1, le=180)
    is_active: bool | None = None
    reason: str | None = Field(default=None, max_length=300)


def _fail(db: Session, exc: Exception) -> HTTPException:
    db.rollback()
    if isinstance(exc, PermissionDeniedError):
        return HTTPException(status.HTTP_403_FORBIDDEN, str(exc))
    return HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))


@router.get("", response_model=list[MenuItemOut])
def list_menu(_: AdminUser, db: DB, include_inactive: bool = True) -> list[MenuItem]:
    return service.list_items(db, include_inactive=include_inactive)


@router.post("", response_model=MenuItemOut, status_code=status.HTTP_201_CREATED)
def create_menu_item(body: MenuItemCreateIn, admin: AdminUser, db: DB) -> MenuItem:
    try:
        item = service.create_item(db, actor=actor_of(admin), **body.model_dump())
    except (service.MenuError, PermissionDeniedError) as exc:
        raise _fail(db, exc) from None
    db.commit()
    live.menu_changed(item.id, "created")
    return item


@router.patch("/{item_id}", response_model=MenuItemOut)
def update_menu_item(item_id: int, body: MenuItemUpdateIn, admin: AdminUser, db: DB) -> MenuItem:
    item = db.get(MenuItem, item_id)
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Dish not found")
    sent = body.model_dump(exclude_unset=True)
    reason = sent.pop("reason", None)
    # Required fields can't be cleared; platform prices can (null = use walk-in price)
    for required in ("name", "price_paise", "prep_minutes", "is_active"):
        if required in sent and sent[required] is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"{required} can't be empty")
    try:
        service.update_item(db, actor=actor_of(admin), item=item, changes=sent, reason=reason)
    except (service.MenuError, PermissionDeniedError) as exc:
        raise _fail(db, exc) from None
    db.commit()
    live.menu_changed(item.id, "updated")
    return item
