"""Live updates (WebSocket /ws): login, origin, roles, revocation, limits, no data leaks."""

import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from starlette.websockets import WebSocketDisconnect

from app.core.db import get_db, get_session_factory
from app.main import app
from app.modules.auth.tokens import create_access_token
from app.modules.live import router as live_router
from app.modules.live.hub import hub
from app.modules.users.models import Role
from tests.test_auth import client, db, make_user, token_for  # noqa: F401  (fixtures)

OPENED: list = []


@pytest.fixture
def live(client: TestClient, db: Session) -> Iterator[TestClient]:  # noqa: F811
    """Same test transaction for the socket's short sessions (never closes it)."""

    # In the app each check opens its own short session. In tests every check shares the
    # one test-transaction session, and a Session isn't thread-safe, so they take turns.
    lock = threading.Lock()

    @contextmanager
    def same_session() -> Iterator[Session]:
        with lock:
            yield db

    def locked_db() -> Iterator[Session]:  # normal API requests take turns too
        with lock:
            yield db

    app.dependency_overrides[get_session_factory] = lambda: same_session
    app.dependency_overrides[get_db] = locked_db
    yield client
    for ctx in OPENED:  # close every test socket so no background threads linger
        try:
            ctx.__exit__(None, None, None)
        except Exception:  # noqa: S110 - already closed by the server
            pass
    OPENED.clear()
    app.dependency_overrides.pop(get_session_factory, None)


@pytest.fixture
def users(live: TestClient, db: Session) -> dict:  # noqa: F811
    out = {}
    for role in ("admin", "cook", "rider"):
        user = make_user(db, Role(role))
        headers = token_for(live, user)
        out[role] = {"user": user, "headers": headers, "token": headers["Authorization"][7:]}
    return out


def open_ws(live: TestClient, **kw):  # noqa: ANN003, ANN201
    ctx = live.websocket_connect("/ws", **kw)
    ws = ctx.__enter__()
    OPENED.append(ctx)
    return ws


def connect_and_login(live: TestClient, token: str, **kw):  # noqa: ANN003, ANN201
    ws = open_ws(live, **kw)
    ws.send_json({"type": "auth", "token": token})
    return ws


def closed_with(ws) -> int:  # noqa: ANN001
    with pytest.raises(WebSocketDisconnect) as exc:
        ws.receive_json()
    return exc.value.code


def make_order(live: TestClient, admin_headers: dict, source: str = "walk_in", ext=None) -> int:  # noqa: ANN001
    dish = live.post(
        "/menu",
        json={"name": f"Dish {uuid.uuid4().hex[:8]}", "price_paise": 24900, "prep_minutes": 10},
        headers=admin_headers,
    ).json()["id"]
    body = {
        "source": source,
        "due_at": (datetime.now(UTC) + timedelta(minutes=30)).isoformat(),
        "items": [{"menu_item_id": dish, "quantity": 1}],
        "customer_name": "Mrs Rao",
        "notes": "less spicy",
    }
    if ext:
        body["external_order_id"] = ext
    r = live.post("/orders", json=body, headers=admin_headers)
    return r


def next_event(ws, type_: str) -> dict:  # noqa: ANN001
    while True:
        msg = ws.receive_json()
        if msg.get("type") == type_:
            return msg


# ---------- logging in ----------


def test_cook_logs_in_and_gets_order_events_without_any_personal_or_money_data(live, users) -> None:  # noqa: ANN001
    ws = connect_and_login(live, users["cook"]["token"])
    assert ws.receive_json() == {"type": "ready", "role": "cook"}
    r = make_order(live, users["admin"]["headers"])
    event = next_event(ws, "order.changed")
    assert event == {
        "type": "order.changed",
        "order_id": r.json()["id"],
        "status": "received",
        "is_delayed": False,
        "change": "created",
    }
    ws.close()


def test_cook_does_not_get_menu_price_events_admin_does(live, users) -> None:  # noqa: ANN001
    cook = connect_and_login(live, users["cook"]["token"])
    admin = connect_and_login(live, users["admin"]["token"])
    cook.receive_json(), admin.receive_json()  # ready
    r = make_order(live, users["admin"]["headers"])  # creates a dish, then an order
    assert next_event(admin, "menu.changed")["change"] == "created"
    # The cook's next message is the ORDER event: the menu (price) event never reached her
    first_for_cook = cook.receive_json()
    assert first_for_cook["type"] == "order.changed"
    assert first_for_cook["order_id"] == r.json()["id"]
    cook.close(), admin.close()


@pytest.mark.parametrize(
    "first_message",
    [
        {"type": "auth", "token": "not-a-token"},
        {"type": "auth"},
        {"type": "hello", "token": "x"},
        ["auth"],
    ],
)
def test_bad_login_is_closed_4401(live, first_message) -> None:  # noqa: ANN001
    ws = open_ws(live)
    ws.send_json(first_message)
    assert closed_with(ws) == 4401


def test_no_login_within_timeout_is_closed(live, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(live_router, "AUTH_TIMEOUT_SECONDS", 0.2)
    ws = open_ws(live)
    assert closed_with(ws) == 4401


def test_expired_token_refused(live, users) -> None:  # noqa: ANN001
    user = users["cook"]["user"]
    old, _ = create_access_token(
        user_id=user.id, role="cook", token_version=user.token_version, ttl=timedelta(seconds=-5)
    )
    assert closed_with(connect_and_login(live, old)) == 4401


def test_rider_has_no_live_screen_yet(live, users) -> None:  # noqa: ANN001
    assert closed_with(connect_and_login(live, users["rider"]["token"])) == 4403


def test_other_websites_cannot_connect(live, users) -> None:  # noqa: ANN001
    with pytest.raises(WebSocketDisconnect) as exc:
        with live.websocket_connect("/ws", headers={"origin": "https://evil.example"}) as ws:
            ws.receive_json()
    assert exc.value.code == 4403


def test_our_own_frontend_origin_is_allowed(live, users) -> None:  # noqa: ANN001
    ws = connect_and_login(
        live, users["cook"]["token"], headers={"origin": "http://localhost:5173"}
    )
    assert ws.receive_json()["type"] == "ready"
    ws.close()


# ---------- revocation ----------


def test_logout_everywhere_ends_the_live_connection(live, users) -> None:  # noqa: ANN001
    ws = connect_and_login(live, users["cook"]["token"])
    ws.receive_json()  # ready
    assert live.post("/auth/logout-all", headers=users["cook"]["headers"]).status_code == 204
    make_order(live, users["admin"]["headers"])  # next event triggers the re-check
    assert closed_with(ws) == 4401


def test_deactivated_user_is_cut_off(live, users) -> None:  # noqa: ANN001
    ws = connect_and_login(live, users["cook"]["token"])
    ws.receive_json()
    cook_id = users["cook"]["user"].id
    r = live.post(
        f"/users/{cook_id}/deactivate",
        json={"reason": "left the job"},
        headers=users["admin"]["headers"],
    )
    assert r.status_code == 200
    make_order(live, users["admin"]["headers"])
    assert closed_with(ws) == 4401


# ---------- only committed changes ----------


def test_failed_change_sends_no_event(live, users) -> None:  # noqa: ANN001
    ws = connect_and_login(live, users["cook"]["token"])
    ws.receive_json()
    ext = f"SWG-{uuid.uuid4().hex[:8]}"
    first = make_order(live, users["admin"]["headers"], "swiggy", ext)
    assert next_event(ws, "order.changed")["order_id"] == first.json()["id"]
    dup = make_order(live, users["admin"]["headers"], "swiggy", ext)
    assert dup.status_code == 409  # refused: must NOT be announced
    third = make_order(live, users["admin"]["headers"])
    assert next_event(ws, "order.changed")["order_id"] == third.json()["id"]
    ws.close()


# ---------- limits & small messages ----------


def test_connection_limit_per_person(live, users, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(hub, "max_per_user", 1)
    first = connect_and_login(live, users["cook"]["token"])
    assert first.receive_json()["type"] == "ready"
    second = connect_and_login(live, users["cook"]["token"])
    assert closed_with(second) == 4429
    first.close()


def test_ping_pong_and_oversized_messages(live, users) -> None:  # noqa: ANN001
    ws = connect_and_login(live, users["cook"]["token"])
    ws.receive_json()
    ws.send_json({"type": "ping"})
    assert ws.receive_json() == {"type": "pong"}
    ws.send_text("x" * 5000)
    assert closed_with(ws) == 1009


def test_hub_refuses_events_carrying_extra_data() -> None:
    with pytest.raises(ValueError, match="may not carry"):
        hub.publish({"type": "order.changed", "customer_name": "Mrs Rao"}, roles={"cook"})
