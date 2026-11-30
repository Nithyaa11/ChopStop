"""Menu management. Only admins (Mom, Aunt) may add dishes, change prices or switch
dishes on/off. Every change is written to the audit log with the old and new values.

Guardrails:
  * admin-only, checked here as well as at the API (defence in depth)
  * names unique ignoring case; prices and prep times range-checked (also by the DB)
  * dishes are never deleted: switch them off (is_active = false) instead
  * price changes are recorded with before/after so nobody can quietly change a price
"""

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.audit import service as audit
from app.modules.menu.models import MAX_ITEM_PRICE_PAISE, MenuItem
from app.modules.users.models import Role
from app.modules.users.service import Actor, PermissionDeniedError

EDITABLE = (
    "name",
    "price_paise",
    "swiggy_price_paise",
    "zomato_price_paise",
    "prep_minutes",
    "is_active",
)
PRICE_FIELDS = ("price_paise", "swiggy_price_paise", "zomato_price_paise")


class MenuError(ValueError):
    """Message is safe to show to the person making the request."""


def _require_admin(actor: Actor) -> None:
    if actor.role != Role.ADMIN.value:
        raise PermissionDeniedError("Only Mom or Aunt (admins) can change the menu")


def _snapshot(item: MenuItem) -> dict[str, Any]:
    return {field: getattr(item, field) for field in EDITABLE}


def _clean_name(name: str) -> str:
    cleaned = " ".join(name.split())
    if not 1 <= len(cleaned) <= 80:
        raise MenuError("Dish name must be 1-80 characters")
    return cleaned


def _check_price(value: int | None, field: str, *, optional: bool) -> None:
    if value is None:
        if not optional:
            raise MenuError(f"{field} is required")
        return
    if not 0 <= value <= MAX_ITEM_PRICE_PAISE:
        raise MenuError(f"{field} must be between ₹0 and ₹{MAX_ITEM_PRICE_PAISE // 100:,}")


def _check_prep(minutes: int) -> None:
    if not 1 <= minutes <= 180:
        raise MenuError("Cooking time must be 1-180 minutes")


def _name_taken(session: Session, name: str, exclude_id: int | None = None) -> bool:
    query = select(MenuItem.id).where(func.lower(MenuItem.name) == name.lower())
    if exclude_id is not None:
        query = query.where(MenuItem.id != exclude_id)
    return session.scalar(query) is not None


def list_items(session: Session, *, include_inactive: bool = True) -> list[MenuItem]:
    query = select(MenuItem).order_by(func.lower(MenuItem.name))
    if not include_inactive:
        query = query.where(MenuItem.is_active)
    return list(session.scalars(query))


def create_item(
    session: Session,
    *,
    actor: Actor,
    name: str,
    price_paise: int,
    prep_minutes: int,
    swiggy_price_paise: int | None = None,
    zomato_price_paise: int | None = None,
) -> MenuItem:
    _require_admin(actor)
    clean = _clean_name(name)
    _check_price(price_paise, "Walk-in price", optional=False)
    _check_price(swiggy_price_paise, "Swiggy price", optional=True)
    _check_price(zomato_price_paise, "Zomato price", optional=True)
    _check_prep(prep_minutes)
    if _name_taken(session, clean):
        raise MenuError(f"A dish called '{clean}' already exists")

    item = MenuItem(
        name=clean,
        price_paise=price_paise,
        swiggy_price_paise=swiggy_price_paise,
        zomato_price_paise=zomato_price_paise,
        prep_minutes=prep_minutes,
    )
    session.add(item)
    session.flush()
    audit.record(
        session,
        action="menu.item_created",
        entity_type="menu_item",
        entity_id=item.id,
        actor_user_id=actor.user_id,
        actor_role=actor.role,
        after=_snapshot(item) | {"is_active": True},
    )
    return item


def update_item(
    session: Session,
    *,
    actor: Actor,
    item: MenuItem,
    changes: dict[str, Any],
    reason: str | None = None,
) -> MenuItem:
    """Apply only the given fields. Records exactly what changed, old and new."""
    _require_admin(actor)
    unknown = set(changes) - set(EDITABLE)
    if unknown:
        raise MenuError(f"Can't change: {', '.join(sorted(unknown))}")

    if "name" in changes:
        changes["name"] = _clean_name(changes["name"])
        if _name_taken(session, changes["name"], exclude_id=item.id):
            raise MenuError(f"A dish called '{changes['name']}' already exists")
    if "price_paise" in changes:
        _check_price(changes["price_paise"], "Walk-in price", optional=False)
    for field, label in (
        ("swiggy_price_paise", "Swiggy price"),
        ("zomato_price_paise", "Zomato price"),
    ):
        if field in changes:
            _check_price(changes[field], label, optional=True)
    if "prep_minutes" in changes:
        _check_prep(changes["prep_minutes"])
    if "is_active" in changes and not isinstance(changes["is_active"], bool):
        raise MenuError("is_active must be true or false")

    before_all = _snapshot(item)
    changed = {k: v for k, v in changes.items() if before_all[k] != v}
    if not changed:
        return item  # nothing to do, nothing to record
    for field, value in changed.items():
        setattr(item, field, value)

    only_availability = set(changed) == {"is_active"}
    action = (
        "menu.item_switched_on"
        if only_availability and changed["is_active"]
        else "menu.item_switched_off"
        if only_availability
        else "menu.price_changed"
        if set(changed) & set(PRICE_FIELDS)
        else "menu.item_updated"
    )
    audit.record(
        session,
        action=action,
        entity_type="menu_item",
        entity_id=item.id,
        actor_user_id=actor.user_id,
        actor_role=actor.role,
        before={k: before_all[k] for k in changed},
        after=changed,
        reason=(reason or "").strip() or None,
    )
    return item
