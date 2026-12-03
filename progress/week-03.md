# Week 3 — The screens (frontend)

**Dates:** Sat 5 Dec – Fri 11 Dec 2026 (starting ~4 days ahead)
**Goal:** the real app on the kitchen tablet and phones: login, kitchen screen, orders page, new-order form, menu page, live updates. React + TypeScript (Vite) + Tailwind, installable as an app (PWA).
**Time budget:** 30–60 min per day

## Plan for the week

| Day | Date | Task | Status |
|---|---|---|---|
| 15 | Sat 5 Dec | Frontend skeleton: Vite + React + TS + Tailwind, lint/tests in CI, talks to the API on 8010 | ⬜ |
| 16 | Sun 6 Dec | Login screen + safe session handling (token kept in memory, auto-logout on 401) | ⬜ |
| 17 | Mon 7 Dec | **Kitchen screen** (cook): cards by urgency, Preparing / Ready / Served / Delayed buttons | ⬜ |
| 18 | Tue 8 Dec | **Orders page** (admin): live groups + collapsible "Completed today" / "Cancelled today" | ⬜ |
| 19 | Wed 9 Dec | **New order form**: channel, Swiggy/Zomato number, dishes, due time; duplicate warning | ⬜ |
| 20 | Thu 10 Dec | **Menu page** + live updates with reconnect and a "Live ● / Reconnecting…" badge | ⬜ |
| 21 | Fri 11 Dec | Tablet test, installable app (PWA), week 3 review | ⬜ |

**Guardrails for the screens**
- The screen only shows what the API sends for that role. No hidden "admin bits" in the cook's app.
- Login token in memory (not in browser storage that other scripts could read). Logging out clears everything.
- Everything customers type (names, notes) is shown as plain text, never run as code.
- Big, clear buttons for the kitchen. Confirmation for Cancel. Never act on a double tap (the API already refuses stale taps).

---

## Daily log
