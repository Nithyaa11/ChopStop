"""Orders API: prices from the menu only, no duplicates, sensible due times, no PII in audit."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.audit.models import AuditLog
from app.modules.users.models import Role
from tests.test_auth import client, db, make_user, token_for  # noqa: F401  (fixtures)


@pytest.fixture
def admin_h(client: TestClient, db: Session) -> dict[str, str]:  # noqa: F811
    return token_for(client, make_user(db, Role.ADMIN))


@pytest.fixture
def dishes(client: TestClient, admin_h: dict[str, str]) -> dict[str, int]:  # noqa: F811
    """Greek Salad: walk-in ₹249, Swiggy ₹279, Zomato = walk-in. Paneer Bowl: ₹299."""
    tag = uuid.uuid4().hex[:6]
    greek = client.post(
        "/menu",
        json={
            "name": f"Greek {tag}",
            "price_paise": 24900,
            "swiggy_price_paise": 27900,
            "prep_minutes": 12,
        },
        headers=admin_h,
    ).json()["id"]
    paneer = client.post(
        "/menu",
        json={"name": f"Paneer {tag}", "price_paise": 29900, "prep_minutes": 15},
        headers=admin_h,
    ).json()["id"]
    return {"greek": greek, "paneer": paneer}


def due(minutes: int = 30) -> str:
    return (datetime.now(UTC) + timedelta(minutes=minutes)).isoformat()


def ext() -> str:
    return f"SWG-{uuid.uuid4().hex[:10]}"


def order(client, headers, **overrides):  # noqa: ANN001, ANN201, F811
    body = {"source": "walk_in", "due_at": due(), "items": []} | overrides
    return client.post("/orders", json=body, headers=headers)


# ---------- money ----------


def test_swiggy_order_uses_swiggy_price_and_totals_are_computed(client, admin_h, dishes) -> None:  # noqa: ANN001, F811
    r = order(
        client,
        admin_h,
        source="swiggy",
        external_order_id=ext(),
        items=[
            {"menu_item_id": dishes["greek"], "quantity": 2},
            {"menu_item_id": dishes["paneer"], "quantity": 1},
        ],
    )
    assert r.status_code == 201, r.text
    o = r.json()
    lines = {li["menu_item_id"]: li for li in o["items"]}
    assert lines[dishes["greek"]]["unit_price_paise"] == 27900  # Swiggy price
    assert lines[dishes["paneer"]]["unit_price_paise"] == 29900  # no Swiggy price: walk-in
    assert o["total_paise"] == 2 * 27900 + 29900
    assert (o["status"], o["status_label"]) == ("received", "New")
    assert o["next_statuses"] == ["cancelled", "preparing"]


@pytest.mark.parametrize(("source", "expected"), [("walk_in", 24900), ("zomato", 24900)])
def test_other_channels_use_walk_in_price(client, admin_h, dishes, source, expected) -> None:  # noqa: ANN001, F811
    extra = {"external_order_id": ext()} if source == "zomato" else {}
    r = order(
        client,
        admin_h,
        source=source,
        items=[{"menu_item_id": dishes["greek"], "quantity": 1}],
        **extra,
    )
    assert r.status_code == 201 and r.json()["total_paise"] == expected


@pytest.mark.parametrize(
    "sneaky",
    [
        {"total_paise": 1},
        {"items": [{"menu_item_id": 1, "quantity": 1, "unit_price_paise": 1}]},
        {"status": "completed"},
    ],
)
def test_client_cannot_send_prices_totals_or_status(client, admin_h, sneaky) -> None:  # noqa: ANN001, F811
    """Unknown fields are refused (422), not silently ignored."""
    assert order(client, admin_h, **sneaky).status_code == 422


def test_same_dish_twice_is_merged_and_capped(client, admin_h, dishes) -> None:  # noqa: ANN001, F811
    g = dishes["greek"]
    ok = order(
        client,
        admin_h,
        items=[{"menu_item_id": g, "quantity": 2}, {"menu_item_id": g, "quantity": 3}],
    )
    assert ok.status_code == 201
    assert [(li["menu_item_id"], li["quantity"]) for li in ok.json()["items"]] == [(g, 5)]
    too_many = order(
        client,
        admin_h,
        items=[{"menu_item_id": g, "quantity": 30}, {"menu_item_id": g, "quantity": 30}],
    )
    assert too_many.status_code == 400 and "Max 50" in too_many.text


def test_absurd_total_refused(client, admin_h) -> None:  # noqa: ANN001, F811
    pricey = client.post(
        "/menu",
        json={"name": f"Gold {uuid.uuid4().hex[:6]}", "price_paise": 1_000_000, "prep_minutes": 10},
        headers=admin_h,
    ).json()["id"]
    r = order(client, admin_h, items=[{"menu_item_id": pricey, "quantity": 11}])  # ₹1,10,000
    assert r.status_code == 400 and "safety limit" in r.text


# ---------- duplicates & channels ----------


def test_same_swiggy_order_cannot_be_entered_twice(client, admin_h, dishes) -> None:  # noqa: ANN001, F811
    number = ext()
    body = {
        "source": "swiggy",
        "external_order_id": number,
        "items": [{"menu_item_id": dishes["greek"], "quantity": 1}],
    }
    first = order(client, admin_h, **body)
    assert first.status_code == 201
    second = order(client, admin_h, **body | {"external_order_id": f"  {number}  "})
    assert second.status_code == 409
    assert f"order #{first.json()['id']}" in second.text


@pytest.mark.parametrize("source", ["swiggy", "zomato"])
def test_platform_orders_need_their_number(client, admin_h, dishes, source) -> None:  # noqa: ANN001, F811
    r = order(
        client, admin_h, source=source, items=[{"menu_item_id": dishes["greek"], "quantity": 1}]
    )
    assert r.status_code == 400 and "order number" in r.text


def test_sold_out_dish_cannot_be_ordered(client, admin_h, dishes) -> None:  # noqa: ANN001, F811
    client.patch(f"/menu/{dishes['paneer']}", json={"is_active": False}, headers=admin_h)
    r = order(client, admin_h, items=[{"menu_item_id": dishes["paneer"], "quantity": 1}])
    assert r.status_code == 400 and "sold out" in r.text


def test_unknown_dish_refused(client, admin_h) -> None:  # noqa: ANN001, F811
    r = order(client, admin_h, items=[{"menu_item_id": 999999999, "quantity": 1}])
    assert r.status_code == 400 and "Unknown dish" in r.text


# ---------- due time ----------


@pytest.mark.parametrize(("when", "code"), [(-30, 400), (60 * 24 * 8, 400), (5, 201)])
def test_due_time_must_be_sensible(client, admin_h, dishes, when, code) -> None:  # noqa: ANN001, F811
    r = order(
        client, admin_h, due_at=due(when), items=[{"menu_item_id": dishes["greek"], "quantity": 1}]
    )
    assert r.status_code == code, r.text


def test_due_time_without_timezone_refused(client, admin_h, dishes) -> None:  # noqa: ANN001, F811
    naive = (datetime.now() + timedelta(minutes=30)).replace(tzinfo=None).isoformat()  # noqa: DTZ005
    r = order(
        client, admin_h, due_at=naive, items=[{"menu_item_id": dishes["greek"], "quantity": 1}]
    )
    assert r.status_code == 422


# ---------- privacy & roles ----------


def test_customer_details_never_go_into_the_audit_log(client, db, admin_h, dishes) -> None:  # noqa: ANN001, F811
    r = order(
        client,
        admin_h,
        customer_name="Mrs Rao",
        notes="extra spicy, call 98xxxxxx10",
        items=[{"menu_item_id": dishes["greek"], "quantity": 1}],
    )
    assert r.status_code == 201 and r.json()["customer_name"] == "Mrs Rao"
    entry = db.scalars(
        select(AuditLog).where(
            AuditLog.action == "order.created", AuditLog.entity_id == str(r.json()["id"])
        )
    ).one()
    dumped = str(entry.after) + str(entry.before)
    # Search for the full phone text: just "98" also matches random digits in the
    # timestamp (e.g. ...42.981234), which made this test fail now and then (Day 9, Day 12).
    assert "Rao" not in dumped and "spicy" not in dumped and "98xxxxxx10" not in dumped


@pytest.mark.parametrize("role", [Role.COOK, Role.RIDER])
def test_cook_and_rider_cannot_enter_or_list_orders(client, db, dishes, role) -> None:  # noqa: ANN001, F811
    headers = token_for(client, make_user(db, role))
    assert (
        order(client, headers, items=[{"menu_item_id": dishes["greek"], "quantity": 1}]).status_code
        == 403
    )
    assert client.get("/orders", headers=headers).status_code == 403


def test_open_orders_list_and_single_order(client, admin_h, dishes) -> None:  # noqa: ANN001, F811
    created = order(
        client, admin_h, items=[{"menu_item_id": dishes["greek"], "quantity": 1}]
    ).json()
    listed = client.get("/orders", headers=admin_h).json()
    assert created["id"] in [o["id"] for o in listed]
    one = client.get(f"/orders/{created['id']}", headers=admin_h)
    assert one.status_code == 200 and one.json()["items"][0]["item_name"].startswith("Greek")
    assert client.get("/orders/999999999", headers=admin_h).status_code == 404
