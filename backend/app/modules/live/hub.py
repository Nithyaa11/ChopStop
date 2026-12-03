"""Live updates hub: who is connected, and handing out "something changed" notes.

Design: NOTIFY, THEN FETCH. Events only say what changed (e.g. order 41 is now
"preparing"), never prices, totals, customer names or notes. Screens react by
re-loading through the normal API, which enforces every role rule. So even an event
delivered to the wrong screen would reveal nothing.

Guardrails:
  * events are sent only AFTER the database commit (publish() is called after commit)
  * each event names the roles allowed to receive it; riders get none yet
  * at most MAX_PER_USER connections per person and MAX_TOTAL overall
  * thread-safe: REST handlers run in worker threads, sockets in the event loop

One server process only (like the login rate limiter). With several processes this
would move to Postgres LISTEN/NOTIFY or Redis.
"""

import asyncio
import itertools
import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

MAX_TOTAL = 50
MAX_PER_USER = 5
QUEUE_LIMIT = 100  # a stuck screen can't make the server hold unlimited events

# Fields an event may contain. Anything else is refused, so personal or money data
# can't slip into a live event by accident.
ALLOWED_EVENT_FIELDS = {"type", "order_id", "status", "is_delayed", "change", "menu_item_id"}


@dataclass(eq=False)
class Connection:
    user_id: int
    role: str
    token_version: int
    expires_at: datetime | None
    loop: asyncio.AbstractEventLoop
    queue: asyncio.Queue[dict[str, Any]] = field(
        default_factory=lambda: asyncio.Queue(maxsize=QUEUE_LIMIT)
    )
    id: int = 0
    overflowed: bool = False


class LiveHub:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._connections: dict[int, Connection] = {}
        self._ids = itertools.count(1)
        self.max_total = MAX_TOTAL
        self.max_per_user = MAX_PER_USER

    def register(self, conn: Connection) -> bool:
        with self._lock:
            if len(self._connections) >= self.max_total:
                return False
            if (
                sum(c.user_id == conn.user_id for c in self._connections.values())
                >= self.max_per_user
            ):
                return False
            conn.id = next(self._ids)
            self._connections[conn.id] = conn
            return True

    def unregister(self, conn: Connection) -> None:
        with self._lock:
            self._connections.pop(conn.id, None)

    def count(self) -> int:
        with self._lock:
            return len(self._connections)

    def publish(self, event: dict[str, Any], *, roles: set[str]) -> int:
        """Queue an event for every connection whose role is allowed. Safe from any thread."""
        extra = set(event) - ALLOWED_EVENT_FIELDS
        if extra:
            raise ValueError(f"Live events may not carry: {sorted(extra)}")
        with self._lock:
            targets = [c for c in self._connections.values() if c.role in roles]
        for conn in targets:
            conn.loop.call_soon_threadsafe(_offer, conn, dict(event))
        return len(targets)


def _offer(conn: Connection, event: dict[str, Any]) -> None:
    try:
        conn.queue.put_nowait(event)
    except asyncio.QueueFull:
        conn.overflowed = True  # the socket handler will close it; the screen reconnects


hub = LiveHub()

# Who receives what
KITCHEN_ROLES = {"admin", "cook"}
ADMIN_ROLES = {"admin"}


def order_changed(order_id: int, status: str, is_delayed: bool, change: str) -> None:
    """Call AFTER db.commit(). change: created | status | delay."""
    hub.publish(
        {
            "type": "order.changed",
            "order_id": order_id,
            "status": status,
            "is_delayed": is_delayed,
            "change": change,
        },
        roles=KITCHEN_ROLES,
    )


def menu_changed(menu_item_id: int, change: str) -> None:
    """Call AFTER db.commit(). Prices are admin business, so admins only."""
    hub.publish(
        {"type": "menu.changed", "menu_item_id": menu_item_id, "change": change},
        roles=ADMIN_ROLES,
    )
