"""Kitchen queue: spare-time maths (exact, fixed clock), ordering, and what the cook sees."""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.modules.kitchen.service import build_queue, cook_minutes, timing
from app.modules.users.models import Role
from tests.test_auth import client, db, make_user, token_for  # noqa: F401  (fixtures)

NOW = datetime(2026, 12, 2, 19, 0, tzinfo=UTC)


def t(due_in: float, cook: int = 12, status: str = "received", cooking_for: float | None = None):  # noqa: ANN201
    return timing(
        due_at=NOW + timedelta(minutes=due_in),
        now=NOW,
        cook=cook,
        status=status,
        preparing_since=NOW - timedelta(minutes=cooking_for) if cooking_for is not None else None,
        at_risk_minutes=5,
    )


# ---------- the maths ----------


@pytest.mark.parametrize(
    ("due_in", "cook", "spare", "urgency"),
    [
        (30, 12, 18, "ok"),  # plenty of time
        (17, 12, 5, "ok"),  # exactly at the threshold: still ok
        (16.9, 12, 4, "at_risk"),  # 4.9 spare counts as 4: err on the side of urgency
        (15, 12, 3, "at_risk"),
        (12, 12, 0, "at_risk"),  # just enough time if they start NOW
        (10, 12, -2, "late"),  # can't make it
        (-5, 12, -17, "late"),  # already overdue
    ],
)
def test_spare_time_and_urgency(due_in, cook, spare, urgency) -> None:  # noqa: ANN001
    result = t(due_in, cook)
    assert (result.spare_minutes, result.urgency) == (spare, urgency)


def test_preparing_counts_time_already_cooked() -> None:
    r = t(due_in=6, cook=12, status="preparing", cooking_for=8)  # 4 min left to cook
    assert (r.remaining_cook_minutes, r.spare_minutes, r.urgency) == (4, 2, "at_risk")


def test_cooking_longer_than_expected_leaves_zero_not_negative() -> None:
    r = t(due_in=10, cook=12, status="preparing", cooking_for=20)
    assert r.remaining_cook_minutes == 0 and r.spare_minutes == 10


def test_ready_orders_wait_and_are_never_flagged() -> None:
    r = t(due_in=-30, cook=12, status="ready")
    assert (r.remaining_cook_minutes, r.urgency) == (0, "waiting")


def test_timezone_is_required() -> None:
    with pytest.raises(ValueError):
        timing(
            due_at=datetime(2026, 12, 2, 19, 30),
            now=NOW,
            cook=10,
            status="received",  # noqa: DTZ001
            preparing_since=None,
            at_risk_minutes=5,
        )


def test_order_cook_time_is_its_slowest_dish() -> None:
    order = SimpleNamespace(items=[SimpleNamespace(prep_minutes=m) for m in (8, 15, 12)])
    assert cook_minutes(order) == 15


# ---------- ordering ----------


def fake(id_: int, status: str, due_in: int, cook: int = 10) -> SimpleNamespace:
    return SimpleNamespace(
        id=id_,
        status=status,
        due_at=NOW + timedelta(minutes=due_in),
        status_changed_at=NOW,
        items=[SimpleNamespace(prep_minutes=cook)],
    )


def test_queue_order_most_urgent_first_ready_last_finished_hidden() -> None:
    orders = [
        fake(1, "received", 60),  # ok, spare 50
        fake(2, "ready", 5),  # waiting: always last
        fake(3, "received", 8),  # late (spare -2)
        fake(4, "received", 13),  # at risk (spare 3)
        fake(5, "received", 25),  # ok, spare 15: before #1
        fake(6, "out_for_delivery", 1),  # not the kitchen's job any more
        fake(7, "completed", 1),
        fake(8, "cancelled", 1),
    ]
    queue = build_queue(orders, now=NOW)
    assert [tk.order.id for tk in queue] == [3, 4, 5, 1, 2]
    assert [tk.timing.urgency for tk in queue] == ["late", "at_risk", "ok", "ok", "waiting"]


# ---------- the API ----------


@pytest.fixture
def heads(client: TestClient, db: Session) -> dict[str, dict[str, str]]:  # noqa: F811
    return {r: token_for(client, make_user(db, Role(r))) for r in ("admin", "cook", "rider")}


def make_order(
    client,  # noqa: F811 (pytest fixture passed in)
    heads,
    *,
    due_in: int,
    prep: int = 12,
    notes: str | None = None,  # noqa: ANN001, F811
    customer: str | None = None,
) -> int:
    dish = client.post(
        "/menu",
        json={"name": f"Dish {uuid.uuid4().hex[:8]}", "price_paise": 24900, "prep_minutes": prep},
        headers=heads["admin"],
    ).json()["id"]
    r = client.post(
        "/orders",
        json={
            "source": "walk_in",
            "due_at": (datetime.now(UTC) + timedelta(minutes=due_in)).isoformat(),
            "items": [{"menu_item_id": dish, "quantity": 2}],
            "notes": notes,
            "customer_name": customer,
        },
        headers=heads["admin"],
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


def queue(client, headers):  # noqa: ANN001, ANN201, F811
    r = client.get("/kitchen/queue", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def test_cook_sees_dishes_and_notes_but_no_money_or_names(client, heads) -> None:  # noqa: ANN001, F811
    oid = make_order(client, heads, due_in=40, notes="less spicy", customer="Mrs Rao")
    ticket = next(tk for tk in queue(client, heads["cook"])["tickets"] if tk["id"] == oid)
    assert set(ticket) == {
        "id",
        "source",
        "source_label",
        "external_order_id",
        "status",
        "status_label",
        "is_delayed",
        "delay_reason",
        "due_at",
        "notes",
        "items",
        "cook_minutes",
        "remaining_cook_minutes",
        "spare_minutes",
        "urgency",
        "buttons",
    }
    assert ticket["items"][0]["quantity"] == 2 and set(ticket["items"][0]) == {
        "item_name",
        "quantity",
    }
    assert ticket["notes"] == "less spicy" and ticket["source_label"] == "Walk-in"
    raw = client.get("/kitchen/queue", headers=heads["cook"]).text
    assert "Mrs Rao" not in raw and "price" not in raw and "total" not in raw

    # The price as a VALUE anywhere in the response (not as text: "24900" could also
    # appear inside a timestamp's digits by chance, like the Day 12 flaky test).
    def values(node):  # noqa: ANN001, ANN202
        if isinstance(node, dict):
            for v in node.values():
                yield from values(v)
        elif isinstance(node, list):
            for v in node:
                yield from values(v)
        else:
            yield node

    assert 24900 not in list(values(client.get("/kitchen/queue", headers=heads["cook"]).json()))


def test_urgent_order_comes_first_and_counts_add_up(client, heads) -> None:  # noqa: ANN001, F811
    relaxed = make_order(client, heads, due_in=120, prep=10)
    urgent = make_order(client, heads, due_in=14, prep=12)  # spare ~1-2 min: at risk
    q = queue(client, heads["cook"])
    ids = [tk["id"] for tk in q["tickets"]]
    assert ids.index(urgent) < ids.index(relaxed)
    assert next(tk for tk in q["tickets"] if tk["id"] == urgent)["urgency"] == "at_risk"
    assert sum(q["counts"].values()) == len(q["tickets"]) and q["at_risk_minutes"] == 5


def test_cook_buttons_on_the_queue(client, heads) -> None:  # noqa: ANN001, F811
    oid = make_order(client, heads, due_in=40)
    tk = next(t_ for t_ in queue(client, heads["cook"])["tickets"] if t_["id"] == oid)
    assert tk["buttons"] == ["preparing"]  # admin would also see "cancelled"
    admin_tk = next(t_ for t_ in queue(client, heads["admin"])["tickets"] if t_["id"] == oid)
    assert admin_tk["buttons"] == ["cancelled", "preparing"]


def test_finished_and_cancelled_orders_leave_the_queue(client, heads) -> None:  # noqa: ANN001, F811
    served = make_order(client, heads, due_in=40)
    for a, b in (("received", "preparing"), ("preparing", "ready"), ("ready", "completed")):
        client.post(
            f"/orders/{served}/status",
            json={"from_status": a, "to_status": b},
            headers=heads["cook"],
        )
    cancelled = make_order(client, heads, due_in=40)
    client.post(
        f"/orders/{cancelled}/status",
        json={"from_status": "received", "to_status": "cancelled", "reason": "customer left"},
        headers=heads["admin"],
    )
    ids = [tk["id"] for tk in queue(client, heads["cook"])["tickets"]]
    assert served not in ids and cancelled not in ids


def test_rider_has_no_kitchen_screen(client, heads) -> None:  # noqa: ANN001, F811
    assert client.get("/kitchen/queue", headers=heads["rider"]).status_code == 403
