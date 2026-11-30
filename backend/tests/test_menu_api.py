"""Menu API: admin-only, every change audited, prices range-checked."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.modules.audit.models import AuditLog
from app.modules.menu.models import MenuItem
from app.modules.users.models import Role
from tests.test_auth import client, db, make_user, token_for  # noqa: F401  (fixtures)


def dish_name() -> str:
    return f"Greek Salad {uuid.uuid4().hex[:6]}"


@pytest.fixture
def admin_h(client: TestClient, db: Session) -> dict[str, str]:  # noqa: F811
    return token_for(client, make_user(db, Role.ADMIN))


def create(client: TestClient, headers: dict[str, str], **overrides: object):  # noqa: ANN201, F811
    body = {"name": dish_name(), "price_paise": 24900, "prep_minutes": 12} | overrides
    return client.post("/menu", json=body, headers=headers)


def audit_actions(db: Session, item_id: int) -> list[AuditLog]:  # noqa: F811
    return list(
        db.scalars(
            select(AuditLog)
            .where(AuditLog.entity_type == "menu_item", AuditLog.entity_id == str(item_id))
            .order_by(AuditLog.id)
        )
    )


def test_admin_adds_a_dish_and_it_is_audited(client, db, admin_h) -> None:  # noqa: ANN001, F811
    r = create(client, admin_h, swiggy_price_paise=27900)
    assert r.status_code == 201, r.text
    item = r.json()
    assert (item["price_paise"], item["swiggy_price_paise"], item["zomato_price_paise"]) == (
        24900,
        27900,
        None,
    )
    (entry,) = audit_actions(db, item["id"])
    assert entry.action == "menu.item_created"
    assert entry.after["price_paise"] == 24900


@pytest.mark.parametrize("role", [Role.COOK, Role.RIDER])
def test_cook_and_rider_cannot_see_or_change_menu(client, db, role) -> None:  # noqa: ANN001, F811
    headers = token_for(client, make_user(db, role))
    assert client.get("/menu", headers=headers).status_code == 403  # prices are hidden
    assert create(client, headers).status_code == 403


def test_duplicate_name_ignoring_case_rejected(client, admin_h) -> None:  # noqa: ANN001, F811
    name = dish_name()
    assert create(client, admin_h, name=name).status_code == 201
    r = create(client, admin_h, name=f"  {name.upper()}  ")
    assert r.status_code == 400 and "already exists" in r.text


@pytest.mark.parametrize(
    "bad",
    [
        {"price_paise": -1},
        {"price_paise": 1_000_001},  # over ₹10,000
        {"swiggy_price_paise": 1_000_001},
        {"prep_minutes": 0},
        {"prep_minutes": 181},
        {"name": ""},
        {"id": 5},  # unknown field: refused, not ignored
        {"price_paise": 249.5},  # paise must be whole numbers
    ],
)
def test_bad_dish_values_rejected(client, admin_h, bad) -> None:  # noqa: ANN001, F811
    assert create(client, admin_h, **bad).status_code == 422


def test_price_change_records_old_and_new_with_reason(client, db, admin_h) -> None:  # noqa: ANN001, F811
    item_id = create(client, admin_h).json()["id"]
    r = client.patch(
        f"/menu/{item_id}",
        json={"price_paise": 26900, "reason": "vegetable prices went up"},
        headers=admin_h,
    )
    assert r.status_code == 200 and r.json()["price_paise"] == 26900
    last = audit_actions(db, item_id)[-1]
    assert last.action == "menu.price_changed"
    assert (last.before, last.after) == ({"price_paise": 24900}, {"price_paise": 26900})
    assert last.reason == "vegetable prices went up"


def test_platform_price_can_be_cleared_back_to_walk_in(client, db, admin_h) -> None:  # noqa: ANN001, F811
    item_id = create(client, admin_h, zomato_price_paise=29900).json()["id"]
    r = client.patch(f"/menu/{item_id}", json={"zomato_price_paise": None}, headers=admin_h)
    assert r.status_code == 200 and r.json()["zomato_price_paise"] is None
    item = db.get(MenuItem, item_id)
    assert item.price_for("zomato") == item.price_paise == 24900


def test_switching_off_is_its_own_audit_action(client, db, admin_h) -> None:  # noqa: ANN001, F811
    item_id = create(client, admin_h).json()["id"]
    client.patch(f"/menu/{item_id}", json={"is_active": False}, headers=admin_h)
    client.patch(f"/menu/{item_id}", json={"is_active": True}, headers=admin_h)
    actions = [a.action for a in audit_actions(db, item_id)]
    assert actions == ["menu.item_created", "menu.item_switched_off", "menu.item_switched_on"]


def test_no_change_means_no_audit_noise(client, db, admin_h) -> None:  # noqa: ANN001, F811
    item_id = create(client, admin_h).json()["id"]
    client.patch(f"/menu/{item_id}", json={"price_paise": 24900}, headers=admin_h)
    assert len(audit_actions(db, item_id)) == 1


@pytest.mark.parametrize("field", ["name", "price_paise", "prep_minutes", "is_active"])
def test_required_fields_cannot_be_cleared(client, admin_h, field) -> None:  # noqa: ANN001, F811
    item_id = create(client, admin_h).json()["id"]
    r = client.patch(f"/menu/{item_id}", json={field: None}, headers=admin_h)
    assert r.status_code == 400


def test_unknown_dish_is_404(client, admin_h) -> None:  # noqa: ANN001, F811
    assert (
        client.patch("/menu/999999999", json={"is_active": False}, headers=admin_h).status_code
        == 404
    )


def test_database_enforces_platform_price_limits(db: Session) -> None:  # noqa: F811
    """Migration 0007's CHECKs (written by hand) really exist."""
    with pytest.raises(IntegrityError):
        db.execute(
            text(
                "INSERT INTO menu_items (name, price_paise, prep_minutes, zomato_price_paise) "
                "VALUES (:n, 100, 10, -5)"
            ),
            {"n": dish_name()},
        )
        db.flush()
