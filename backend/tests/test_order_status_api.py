"""Status buttons, delay flag and cancelling: who may tap what, races, audit, no prices.

The expected permissions below are written out by hand (not imported from the code),
so this test checks the rules instead of repeating them.
"""

import itertools
import uuid
from collections import deque
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.audit.models import AuditLog
from app.modules.orders.models import Source, Status, allowed_next
from app.modules.users.models import Role
from tests.test_auth import client, db, make_user, token_for  # noqa: F401  (fixtures)

S = Status
# What the cook may tap, by hand: start cooking, food ready, and "Served" for walk-ins.
COOK_STEPS = {(S.RECEIVED, S.PREPARING), (S.PREPARING, S.READY)}
COOK_WALK_IN_STEPS = {(S.READY, S.COMPLETED)}


@pytest.fixture
def heads(client: TestClient, db: Session) -> dict[str, dict[str, str]]:  # noqa: F811
    return {
        "admin": token_for(client, make_user(db, Role.ADMIN)),
        "cook": token_for(client, make_user(db, Role.COOK)),
        "rider": token_for(client, make_user(db, Role.RIDER)),
    }


@pytest.fixture
def dish(client: TestClient, heads) -> int:  # noqa: ANN001, F811
    r = client.post(
        "/menu",
        json={"name": f"Greek {uuid.uuid4().hex[:6]}", "price_paise": 24900, "prep_minutes": 12},
        headers=heads["admin"],
    )
    return r.json()["id"]


def new_order(client: TestClient, heads, dish: int, source: str = "swiggy") -> int:  # noqa: ANN001, F811
    body = {
        "source": source,
        "due_at": (datetime.now(UTC) + timedelta(minutes=30)).isoformat(),
        "items": [{"menu_item_id": dish, "quantity": 1}],
    }
    if source in ("swiggy", "zomato"):
        body["external_order_id"] = f"X-{uuid.uuid4().hex[:10]}"
    r = client.post("/orders", json=body, headers=heads["admin"])
    assert r.status_code == 201, r.text
    return r.json()["id"]


def tap(client: TestClient, headers, order_id: int, old: str, new: str, reason=None):  # noqa: ANN001, ANN201, F811
    body = {"from_status": old, "to_status": new}
    if reason is not None:
        body["reason"] = reason
    return client.post(f"/orders/{order_id}/status", json=body, headers=headers)


def path_to(source: Source, target: Status) -> list[Status] | None:
    queue: deque[list[Status]] = deque([[S.RECEIVED]])
    while queue:
        p = queue.popleft()
        if p[-1] == target:
            return p
        queue.extend(p + [n] for n in allowed_next(source, p[-1]) if n not in p)
    return None


def walk(client, heads, order_id: int, steps: list[Status]) -> None:  # noqa: ANN001, F811
    for a, b in itertools.pairwise(steps):
        r = tap(client, heads["admin"], order_id, a, b, reason="test reason")
        assert r.status_code == 200, r.text


CASES = [
    (role, src, old, new)
    for role in ("admin", "cook")
    for src in Source
    for old, new in itertools.permutations(Status, 2)
    if path_to(src, old) is not None
]


def test_who_can_tap_what(client, heads, dish) -> None:  # noqa: ANN001, F811
    """Every role x channel x possible step (~230 cases), one set of users.

    One test with a loop instead of 230 parametrized tests: creating and logging in
    fresh users (Argon2 hashing) for each case took over 5 minutes. All mismatches
    are collected and reported together, so nothing is hidden by the first failure.
    """
    mismatches = []
    # A refused tap leaves the order where it was, so the same order is reused for the
    # next case at the same (role, channel, step); a fresh one is built only after a
    # tap succeeds. Same cases, far fewer orders.
    ready: dict[tuple[str, Source, Status], int] = {}
    for role, source, old, new in CASES:
        key = (role, source, old)
        if key not in ready:
            order_id = new_order(client, heads, dish, source)
            walk(client, heads, order_id, path_to(source, old))
            ready[key] = order_id
        order_id = ready[key]
        r = tap(client, heads[role], order_id, old, new, reason="test reason")
        if r.status_code == 200:
            del ready[key]  # it moved on; the next case here needs a fresh order

        channel_ok = new in allowed_next(source, old)
        if role == "admin":
            role_ok = True
        else:
            role_ok = (old, new) in COOK_STEPS or (
                source == Source.WALK_IN and (old, new) in COOK_WALK_IN_STEPS
            )
        expected = 400 if not channel_ok else 200 if role_ok else 403
        if r.status_code != expected:
            mismatches.append(
                f"{role} {source}: {old}->{new}: got {r.status_code}, want {expected}"
            )
    assert len(CASES) > 200
    assert mismatches == []


def test_rider_cannot_tap_anything_yet(client, heads, dish) -> None:  # noqa: ANN001, F811
    order_id = new_order(client, heads, dish)
    assert tap(client, heads["rider"], order_id, "received", "preparing").status_code == 403
    r = client.post(
        f"/orders/{order_id}/delay",
        json={"is_delayed": True, "reason": "rush"},
        headers=heads["rider"],
    )
    assert r.status_code == 403


# ---------- races and double taps ----------


def test_double_tap_and_two_tablets_cannot_skip_a_step(client, heads, dish) -> None:  # noqa: ANN001, F811
    order_id = new_order(client, heads, dish)
    assert tap(client, heads["cook"], order_id, "received", "preparing").status_code == 200
    again = tap(client, heads["cook"], order_id, "received", "preparing")  # double tap
    assert again.status_code == 409 and "already 'preparing'" in again.text
    # Another tablet still showing "New" tries to cancel: refused, must refresh first
    stale = tap(client, heads["admin"], order_id, "received", "cancelled", reason="customer left")
    assert stale.status_code == 409


# ---------- cancelling ----------


@pytest.mark.parametrize("reason", [None, "", "  ", "x"])
def test_cancel_needs_a_real_reason(client, heads, dish, reason) -> None:  # noqa: ANN001, F811
    order_id = new_order(client, heads, dish)
    assert tap(client, heads["admin"], order_id, "received", "cancelled", reason).status_code == 400


def test_cancel_is_recorded_with_reason(client, db, heads, dish) -> None:  # noqa: ANN001, F811
    order_id = new_order(client, heads, dish)
    r = tap(client, heads["admin"], order_id, "received", "cancelled", "customer cancelled on app")
    assert r.status_code == 200 and r.json()["buttons"] == []
    entry = db.scalars(
        select(AuditLog).where(
            AuditLog.action == "order.cancelled", AuditLog.entity_id == str(order_id)
        )
    ).one()
    assert entry.reason == "customer cancelled on app"
    assert (entry.before, entry.after) == ({"status": "received"}, {"status": "cancelled"})


def test_cook_can_never_cancel(client, heads, dish) -> None:  # noqa: ANN001, F811
    order_id = new_order(client, heads, dish)
    assert tap(client, heads["cook"], order_id, "received", "cancelled", "burnt").status_code == 403


# ---------- delay flag ----------


def test_delay_is_a_flag_with_reason_and_can_be_cleared(client, db, heads, dish) -> None:  # noqa: ANN001, F811
    order_id = new_order(client, heads, dish)
    tap(client, heads["cook"], order_id, "received", "preparing")
    url = f"/orders/{order_id}/delay"
    assert client.post(url, json={"is_delayed": True}, headers=heads["cook"]).status_code == 400
    r = client.post(url, json={"is_delayed": True, "reason": "gas ran out"}, headers=heads["cook"])
    assert r.status_code == 200
    assert (r.json()["status"], r.json()["is_delayed"]) == ("preparing", True)  # still preparing
    same = client.post(
        url, json={"is_delayed": True, "reason": "gas ran out"}, headers=heads["cook"]
    )
    assert same.status_code == 200  # repeat: no change, no extra audit row
    cleared = client.post(url, json={"is_delayed": False}, headers=heads["admin"])
    assert cleared.json()["is_delayed"] is False and cleared.json()["delay_reason"] is None
    actions = list(
        db.scalars(
            select(AuditLog.action)
            .where(AuditLog.entity_id == str(order_id), AuditLog.action.like("order.delay%"))
            .order_by(AuditLog.id)
        )
    )
    assert actions == ["order.delay_flagged", "order.delay_cleared"]


def test_finished_orders_cannot_be_flagged(client, heads, dish) -> None:  # noqa: ANN001, F811
    order_id = new_order(client, heads, dish, "walk_in")
    walk(client, heads, order_id, [S.RECEIVED, S.PREPARING, S.READY, S.COMPLETED])
    r = client.post(
        f"/orders/{order_id}/delay",
        json={"is_delayed": True, "reason": "late"},
        headers=heads["admin"],
    )
    assert r.status_code == 400


# ---------- what the cook sees ----------


def test_cook_response_has_no_prices_and_only_her_buttons(client, heads, dish) -> None:  # noqa: ANN001, F811
    order_id = new_order(client, heads, dish)
    r = tap(client, heads["cook"], order_id, "received", "preparing")
    body = r.json()
    assert set(body) == {"id", "status", "status_label", "is_delayed", "delay_reason", "buttons"}
    assert body["buttons"] == ["ready"]  # admin would also see "cancelled"
    admin_view = client.get(f"/orders/{order_id}", headers=heads["admin"]).json()
    assert admin_view["next_statuses"] == ["cancelled", "ready"]


@pytest.mark.parametrize(("source", "label"), [("walk_in", "Served"), ("swiggy", "Delivered")])
def test_completed_label_depends_on_channel(client, heads, dish, source, label) -> None:  # noqa: ANN001, F811
    order_id = new_order(client, heads, dish, source)
    walk(client, heads, order_id, path_to(Source(source), S.COMPLETED))
    assert client.get(f"/orders/{order_id}", headers=heads["admin"]).json()["status_label"] == label


def test_status_change_is_audited_with_who_did_it(client, db, heads, dish) -> None:  # noqa: ANN001, F811
    order_id = new_order(client, heads, dish)
    tap(client, heads["cook"], order_id, "received", "preparing")
    entry = db.scalars(
        select(AuditLog).where(
            AuditLog.action == "order.status_changed", AuditLog.entity_id == str(order_id)
        )
    ).one()
    assert entry.actor_role == "cook" and entry.actor_user_id is not None


def test_unknown_order_is_404(client, heads) -> None:  # noqa: ANN001, F811
    assert tap(client, heads["admin"], 999999999, "received", "preparing").status_code == 404
