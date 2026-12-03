# UI requirements (collected as we go)

What the screens must do, captured when decided so nothing is lost before the
frontend is built (week 3). Each item notes who asked for it and when.

---

## Orders page (admin view: Mom, Aunt)

**Layout: one page, live orders on top, finished orders folded away below.**

```
┌──────────────────────────────────────────────────────────────┐
│  Orders                                    [ + New order ]   │
├──────────────────────────────────────────────────────────────┤
│  🟠 New (3)                                                   │
│     #SWG-4411  Swiggy   Greek Salad ×2    due 7:30   ₹498    │
│     ...                                                      │
│  🔵 Preparing (2)        ⚠ delayed shown as a badge, not a    │
│     ...                     separate column                  │
│  🟢 Ready (1)                                                 │
│     ...                    [ Rider picked up → On the way ]  │
│  🛵 On the way (2)                                            │
│     ...                    [ Delivered ]                     │
├──────────────────────────────────────────────────────────────┤
│  ▸ Completed today (14)      ← collapsed by default; click   │
│  ▸ Cancelled today (1)          to expand the list           │
└──────────────────────────────────────────────────────────────┘
```

- **Completed orders go in a separate, clickable, collapsible box on the same page**,
  closed by default and showing the count, e.g. "Completed today (14) ▸". Clicking
  expands the list. *(Requested by Nithyaa, 28 Nov 2026)*
- Cancelled orders: same idea, in their own collapsed box, with the cancel reason shown.
- Data for both boxes: `GET /orders/finished` (built Day 13). "Today" = the business day in
  IST, starting at midnight for now (setting `BUSINESS_DAY_START_HOUR`; founder question 3d).
  Newest first. Refresh when a live `order.changed` event says an order was completed or cancelled.
- Live orders are grouped by step. Inside each group, the most urgent (least spare
  time) is on top.
- "Delayed" is a badge on the order card (with its reason), not its own group,
  because delay is a flag, not a status.

## Who sees which screen (decided 28 Nov 2026)

| Role | People | Screens |
|---|---|---|
| admin | Mom, Aunt | Everything: orders page, kitchen/food page, menu & prices, groceries, accounts, money, reports |
| cook | Hired cook | **Kitchen screen only**: orders to cook (dish, quantity, due time, notes), buttons Preparing / Ready. No prices, totals, customer details, money or accounts |
| rider | 2 delivery boys | **My deliveries only**: orders assigned to them, with customer name, address and phone **until delivered** (then hidden), buttons Picked up → On the way / Delivered |
| (none) | Helper | No login for now |

## Buttons per role (built Day 10, 1 Dec 2026)

| Role | Buttons on an order card |
|---|---|
| admin (Mom, Aunt) | Every next step for that channel, plus **Cancel** (asks for a reason) |
| cook | **Start preparing**, **Ready**, and **Served** for walk-ins; **Delayed** (asks why). Never Cancel |
| rider | None yet; **Picked up → On the way** and **Delivered** come with delivery assignment (week 4) |

- The API returns `buttons` for the person looking: show exactly those, nothing else.
- Each tap sends the status the screen showed (`from_status`). If another tablet already
  moved the order, the app gets "already X, refresh": show that and refresh the card.

## Kitchen screen (cook; built Day 11, 2 Dec 2026)

Data: `GET /kitchen/queue`. Order cards, most urgent first:

```
 LATE (1)        #41 Walk-in   Paneer Bowl ×2      due 7:10  (-3 min)   [Start preparing]
 AT RISK (2)     #SWG-4411     Greek Salad ×2      due 7:18  (2 min)    [Ready]  Preparing 8/12 min
 OK (5)          ...
 WAITING (1)     #39 Walk-in   Greek Salad ×1      Ready                [Served]
```

- Colours: **late = red**, **at risk = orange**, ok = normal, waiting (ready) = grey, at the bottom.
- Show the dishes + quantities, the **notes** ("less spicy"), the Swiggy/Zomato number (to match the packet), the due time and the spare minutes.
- **Never** show prices, totals or customer names on this screen (the API doesn't send them).
- "Delayed" badge with its reason.
- Buttons = exactly the `buttons` list in the response.
- The at-risk threshold (default 5 min) is a setting: `KITCHEN_AT_RISK_MINUTES`.

## Live updates (built Day 12, 3 Dec 2026)

- Every screen opens the live connection after login and **re-loads its data** when an event arrives (the event itself has no details on purpose).
- If the connection closes with **4401**, send the person back to the login screen. On a network drop, reconnect after a few seconds (with a growing wait).
- Kitchen screen: on `order.changed`, re-load `GET /kitchen/queue`. Admin orders page: re-load `GET /orders`. Menu page: on `menu.changed`, re-load `GET /menu`.
- Show a small "Live ●" / "Reconnecting…" indicator so nobody trusts a stale screen.

## Status names on screen

| Stored value | Shown as |
|---|---|
| `received` | New |
| `preparing` | Preparing |
| `ready` | Ready |
| `out_for_delivery` | **On the way** |
| `completed` | **Delivered** (Swiggy, Zomato, subscription) / **Served** (walk-in) |
| `cancelled` | Cancelled |

(Source of truth: `STATUS_LABELS` in `backend/app/modules/orders/models.py`.)

## Order steps by channel (enforced by the database)

- **Swiggy, Zomato, subscription:** Ready → **rider picks up → On the way** → Delivered = Completed.
  Can't jump from Ready to Completed. *(Requested by Nithyaa, 28 Nov 2026)*
- **Walk-in (customers eat at the table):** Ready → the helper takes the food to the table → **Served** = Completed. Never "On the way". *(Clarified by Nithyaa, 29 Nov 2026)*
- On screen, "Completed" is shown as **"Delivered"** for delivery channels and **"Served"** for walk-ins.
- Open: the helper has no login, so who taps "Served": the cook, Mom/Aunt, or a simple helper login? (founder-questions 3f-2)
- Buttons shown on a card are only the next steps allowed for that channel.

## Open questions (for the founders)

1. Swiggy/Zomato deliveries: our system isn't told when the platform's rider
   delivers. Who taps "Delivered"? Or should orders auto-complete after X minutes
   "On the way"? (Default for now: someone taps it.)
2. "Today" for the completed box means since midnight IST. Or since opening time?
