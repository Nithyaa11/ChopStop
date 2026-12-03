"""WebSocket for live updates: ws://host/ws

Protocol
  1. Connect. Within AUTH_TIMEOUT_SECONDS send {"type": "auth", "token": "<access token>"}.
     (The token goes inside the connection, never in the URL: URLs end up in logs.)
  2. Server answers {"type": "ready", "role": ...} and then sends events as they happen.
  3. Optionally send {"type": "ping"} to get {"type": "pong"}.

Close codes: 4401 not logged in / session ended · 4403 not allowed (wrong origin or
role) · 4429 too many connections · 1009 message too big · 1013 fell too far behind.

Guardrails:
  * Origin must be one of CORS_ORIGINS (blocks other websites using a staff member's
    browser to listen in). Non-browser clients send no Origin and must still log in.
  * Login is checked like any request: valid token, active user, same token_version.
    It is re-checked when each event is about to be sent and at least every
    RECHECK_SECONDS, so logout-everywhere / deactivation / role change / token expiry
    end the connection promptly.
  * Riders have no live screen yet (4403).
  * Only tiny client messages are accepted (auth, ping); anything else is ignored.
"""

import asyncio
import json
from datetime import UTC, datetime
from typing import Annotated, Any

from anyio import to_thread
from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect

from app.core.config import get_settings
from app.core.db import SessionFactory, get_session_factory
from app.modules.auth.tokens import InvalidTokenError, decode_access_token
from app.modules.live.hub import KITCHEN_ROLES, Connection, hub
from app.modules.users.models import User

router = APIRouter(tags=["live updates"])

AUTH_TIMEOUT_SECONDS = 5.0
RECHECK_SECONDS = 30.0
MAX_CLIENT_MESSAGE = 4096

NOT_LOGGED_IN, NOT_ALLOWED, TOO_MANY = 4401, 4403, 4429
TOO_BIG, FELL_BEHIND = 1009, 1013


def _still_valid(sessions: SessionFactory, user_id: int, version: int) -> str | None:
    """Return the user's role if the login is still good, else None."""
    with sessions() as db:
        user = db.get(User, user_id, populate_existing=True)
        if user is None or not user.is_active or user.token_version != version:
            return None
        return user.role


def _expired(expires_at: datetime | None) -> bool:
    return expires_at is not None and datetime.now(UTC) >= expires_at


async def _close(ws: WebSocket, code: int, reason: str = "") -> None:
    try:
        await ws.close(code=code, reason=reason)
    except RuntimeError:
        pass  # already closed


@router.websocket("/ws")
async def live_updates(
    ws: WebSocket, sessions: Annotated[SessionFactory, Depends(get_session_factory)]
) -> None:
    origin = ws.headers.get("origin")
    if origin is not None and origin not in get_settings().cors_origin_list:
        await _close(ws, NOT_ALLOWED, "origin not allowed")
        return
    await ws.accept()

    # ---- 1. log in ----
    try:
        raw = await asyncio.wait_for(ws.receive_text(), timeout=AUTH_TIMEOUT_SECONDS)
    except (TimeoutError, WebSocketDisconnect):
        await _close(ws, NOT_LOGGED_IN, "log in first")
        return
    if len(raw) > MAX_CLIENT_MESSAGE:
        await _close(ws, TOO_BIG)
        return
    try:
        msg = json.loads(raw)
        if not isinstance(msg, dict) or msg.get("type") != "auth":
            raise ValueError
        claims = decode_access_token(str(msg.get("token", "")))
    except (ValueError, InvalidTokenError):
        await _close(ws, NOT_LOGGED_IN, "log in first")
        return

    role = await to_thread.run_sync(_still_valid, sessions, claims.user_id, claims.token_version)
    if role is None or _expired(claims.expires_at):
        await _close(ws, NOT_LOGGED_IN, "session ended")
        return
    if role not in KITCHEN_ROLES:
        await _close(ws, NOT_ALLOWED, "no live screen for this role yet")
        return

    conn = Connection(
        user_id=claims.user_id,
        role=role,
        token_version=claims.token_version,
        expires_at=claims.expires_at,
        loop=asyncio.get_running_loop(),
    )
    if not hub.register(conn):
        await _close(ws, TOO_MANY, "too many live connections")
        return

    try:
        await ws.send_json({"type": "ready", "role": role})
        await _serve(ws, conn, sessions)
    finally:
        hub.unregister(conn)


async def _serve(ws: WebSocket, conn: Connection, sessions: SessionFactory) -> None:
    async def recheck() -> bool:
        if _expired(conn.expires_at):
            return False
        role = await to_thread.run_sync(_still_valid, sessions, conn.user_id, conn.token_version)
        return role == conn.role  # a role change also ends the connection

    async def send_events() -> int:
        while True:
            try:
                event: dict[str, Any] = await asyncio.wait_for(conn.queue.get(), RECHECK_SECONDS)
            except TimeoutError:
                event = {}
            if conn.overflowed:
                return FELL_BEHIND
            if not await recheck():
                return NOT_LOGGED_IN
            if event:
                await ws.send_json(event)

    async def read_client() -> int:
        while True:
            try:
                raw = await ws.receive_text()
            except WebSocketDisconnect:
                return 0
            if len(raw) > MAX_CLIENT_MESSAGE:
                return TOO_BIG
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if isinstance(msg, dict) and msg.get("type") == "ping":
                await ws.send_json({"type": "pong"})

    tasks = {asyncio.create_task(send_events()), asyncio.create_task(read_client())}
    done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for task in pending:
        task.cancel()
    code = next(iter(done)).result()
    if code:
        await _close(ws, code)
