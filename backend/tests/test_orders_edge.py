"""Edge cases from a real busy day: menu changes after ordering, exact limits, Indian
languages, simultaneous duplicate entry, +05:30 times, and the business day."""

import uuid
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.modules.orders import service
from app.modules.users.models import Role
from tests.test_auth import client, db, make_user, token_for  # noqa: F401  (fixtures)

IST = "Asia/Kolkata"


@pytest.fixture
def admin_h(client: TestClient, db: Session) -> dict[str, str]:  # noqa: F811
    return token_for(client, make_user(db, Role.ADMIN))


def dish(client: TestClient, headers: dict, price: int = 24900, name: str | None = None) -> int:  # noqa: F811
    r = client.post(
        "/menu",
        json={
            "name": name or f"Dish {uuid.uuid4().hex[:8]}",
            "price_paise": price,
            "prep_minutes": 10,
        },
        headers=headers,
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


def order(client: TestClient, headers: dict, items: list, **extra):  # noqa: ANN003, ANN201, F811
    body = {
        "source": "walk_in",
        "due_at": (datetime.now(UTC) + timedelta(minutes=30)).isoformat(),
        "items": items,
    } | extra
    return client.post("/orders", json=body, headers=headers)


# ---------- menu changes after an order is taken ----------


def test_menu_changes_never_rewrite_existing_orders(client, admin_h) -> None:  # noqa: ANN001, F811
    d = dish(client, admin_h, 24900, name=f"Greek Salad {uuid.uuid4().hex[:6]}")
    placed = order(client, admin_h, [{"menu_item_id": d, "quantity": 2}]).json()
    client.patch(
        f"/menu/{d}",
        json={
            "price_paise": 29900,
            "name": f"Big Greek {uuid.uuid4().hex[:6]}",
            "prep_minutes": 20,
        },
        headers=admin_h,
    )
    client.patch(f"/menu/{d}", json={"is_active": False}, headers=admin_h)
    again = client.get(f"/orders/{placed['id']}", headers=admin_h).json()
    assert again["items"] == placed["items"]  # name, price, cook time as they were
    assert again["total_paise"] == placed["total_paise"] == 2 * 24900


# ---------- exact limits ----------


def test_order_total_exactly_at_the_cap_is_allowed_one_paisa_more_is_not(client, admin_h) -> None:  # noqa: ANN001, F811
    big, one_paisa = dish(client, admin_h, 1_000_000), dish(client, admin_h, 1)
    at_cap = order(client, admin_h, [{"menu_item_id": big, "quantity": 10}])  # ₹1,00,000
    assert at_cap.status_code == 201 and at_cap.json()["total_paise"] == 10_000_000
    over = order(
        client,
        admin_h,
        [{"menu_item_id": big, "quantity": 10}, {"menu_item_id": one_paisa, "quantity": 1}],
    )
    assert over.status_code == 400 and "safety limit" in over.text


def test_thirty_lines_allowed_thirty_one_refused(client, admin_h) -> None:  # noqa: ANN001, F811
    ids = [dish(client, admin_h, 100) for _ in range(31)]
    assert (
        order(client, admin_h, [{"menu_item_id": i, "quantity": 1} for i in ids[:30]]).status_code
        == 201
    )
    assert (
        order(client, admin_h, [{"menu_item_id": i, "quantity": 1} for i in ids]).status_code == 422
    )


# ---------- languages, emoji, whitespace ----------


def test_indian_languages_and_emoji_kept_exactly(client, admin_h) -> None:  # noqa: ANN001, F811
    name = f"பன்னீர் சாலட் 🥗 {uuid.uuid4().hex[:4]}"
    d = dish(client, admin_h, name=name)
    r = order(
        client,
        admin_h,
        [{"menu_item_id": d, "quantity": 1}],
        customer_name="श्रीमती राव",
        notes="कम मसाला · less spicy 🌶️",
    )
    assert r.status_code == 201
    body = r.json()
    assert body["items"][0]["item_name"] == name
    assert body["customer_name"] == "श्रीमती राव" and body["notes"] == "कम मसाला · less spicy 🌶️"


def test_blank_name_and_notes_become_empty_and_long_notes_refused(client, admin_h) -> None:  # noqa: ANN001, F811
    d = dish(client, admin_h)
    r = order(
        client, admin_h, [{"menu_item_id": d, "quantity": 1}], customer_name="   ", notes="\n\t "
    )
    assert r.status_code == 201 and r.json()["customer_name"] is None and r.json()["notes"] is None
    assert (
        order(client, admin_h, [{"menu_item_id": d, "quantity": 1}], notes="x" * 501).status_code
        == 422
    )


# ---------- two people entering the same Swiggy order at the same moment ----------


def test_simultaneous_duplicate_is_a_clean_409_not_a_crash(client, admin_h, monkeypatch) -> None:  # noqa: ANN001, F811
    """Simulates the race: the second entry passes the 'already exists?' check because
    the first wasn't saved yet, so only the database's unique constraint stops it."""
    d = dish(client, admin_h)
    number = f"SWG-{uuid.uuid4().hex[:8]}"
    body = dict(source="swiggy", external_order_id=number)
    first = order(client, admin_h, [{"menu_item_id": d, "quantity": 1}], **body)
    assert first.status_code == 201
    real_find = service._find_existing
    monkeypatch.setattr(
        service, "_find_existing", lambda *a, **k: None
    )  # the pre-check "misses" it
    try:
        second = order(client, admin_h, [{"menu_item_id": d, "quantity": 1}], **body)
    finally:
        monkeypatch.setattr(service, "_find_existing", real_find)
    assert second.status_code == 409 and number in second.text
    # and the system keeps working normally afterwards
    assert order(client, admin_h, [{"menu_item_id": d, "quantity": 1}]).status_code == 201


# ---------- Indian time ----------


def test_ist_due_time_round_trips_to_the_same_moment(client, admin_h) -> None:  # noqa: ANN001, F811
    d = dish(client, admin_h)
    due_ist = (datetime.now(UTC) + timedelta(minutes=45)).astimezone(ZoneInfo(IST))
    r = order(client, admin_h, [{"menu_item_id": d, "quantity": 1}], due_at=due_ist.isoformat())
    assert r.status_code == 201
    assert datetime.fromisoformat(r.json()["due_at"]) == due_ist


# ---------- business day (pure maths) ----------


@pytest.mark.parametrize(
    ("start_hour", "start_utc", "end_utc"),
    [
        (0, "2026-12-02T18:30:00+00:00", "2026-12-03T18:30:00+00:00"),  # midnight IST
        (6, "2026-12-03T00:30:00+00:00", "2026-12-04T00:30:00+00:00"),  # 6 AM IST
    ],
)
def test_business_day_window_in_ist(start_hour, start_utc, end_utc) -> None:  # noqa: ANN001
    start, end = service.business_day_window(date(2026, 12, 3), tz_name=IST, start_hour=start_hour)
    assert (start.isoformat(), end.isoformat()) == (start_utc, end_utc)


@pytest.mark.parametrize(
    ("moment_utc", "start_hour", "expected"),
    [
        ("2026-12-03T18:29:00+00:00", 0, date(2026, 12, 3)),  # 23:59 IST
        ("2026-12-03T18:30:00+00:00", 0, date(2026, 12, 4)),  # 00:00 IST: new day
        ("2026-12-03T19:00:00+00:00", 6, date(2026, 12, 3)),  # 00:30 IST: still yesterday's shift
        ("2026-12-04T00:30:00+00:00", 6, date(2026, 12, 4)),  # 06:00 IST: new day
    ],
)
def test_which_business_day_a_moment_belongs_to(moment_utc, start_hour, expected) -> None:  # noqa: ANN001
    moment = datetime.fromisoformat(moment_utc)
    assert service.business_date_of(moment, tz_name=IST, start_hour=start_hour) == expected


# ---------- "Completed today" / "Cancelled today" ----------


def test_finished_today_lists_completed_and_cancelled_only(client, db, admin_h) -> None:  # noqa: ANN001, F811
    d = dish(client, admin_h)
    done = order(client, admin_h, [{"menu_item_id": d, "quantity": 1}]).json()["id"]
    for a, b in (("received", "preparing"), ("preparing", "ready"), ("ready", "completed")):
        client.post(
            f"/orders/{done}/status", json={"from_status": a, "to_status": b}, headers=admin_h
        )
    gone = order(client, admin_h, [{"menu_item_id": d, "quantity": 1}]).json()["id"]
    client.post(
        f"/orders/{gone}/status",
        json={"from_status": "received", "to_status": "cancelled", "reason": "customer left"},
        headers=admin_h,
    )
    still_open = order(client, admin_h, [{"menu_item_id": d, "quantity": 1}]).json()["id"]

    r = client.get("/orders/finished", headers=admin_h)
    assert r.status_code == 200, r.text
    body = r.json()
    completed = [o["id"] for o in body["completed"]]
    cancelled = [o["id"] for o in body["cancelled"]]
    assert done in completed and gone in cancelled
    assert still_open not in completed + cancelled
    assert body["counts"] == {"completed": len(completed), "cancelled": len(cancelled)}
    served = next(o for o in body["completed"] if o["id"] == done)
    assert served["status_label"] == "Served"
    # A different (past) day doesn't show today's orders
    old = client.get("/orders/finished", params={"day": "2026-01-01"}, headers=admin_h).json()
    assert done not in [o["id"] for o in old["completed"]]


@pytest.mark.parametrize("role", [Role.COOK, Role.RIDER])
def test_finished_list_is_admin_only(client, db, role) -> None:  # noqa: ANN001, F811
    headers = token_for(client, make_user(db, role))
    assert client.get("/orders/finished", headers=headers).status_code == 403


def test_bad_day_is_422_not_a_crash(client, admin_h) -> None:  # noqa: ANN001, F811
    assert (
        client.get("/orders/finished", params={"day": "yesterday"}, headers=admin_h).status_code
        == 422
    )


# ---------- settings ----------


def test_business_settings_are_validated() -> None:
    from pydantic import ValidationError

    from tests.test_config import make

    assert make().business_timezone == IST and make().business_day_start_hour == 0
    with pytest.raises(ValidationError):
        make(business_timezone="Mars/Olympus")
    with pytest.raises(ValidationError):
        make(business_day_start_hour=24)
