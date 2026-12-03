# Week 2 — Orders & kitchen

**Dates:** Fri 28 Nov – Fri 5 Dec 2026 (started ~4 days ahead of the original plan)
**Goal:** Orders from all 4 channels (Swiggy, Zomato, subscriptions, walk-ins), no duplicates, a fixed list of allowed status steps, kitchen queue sorted by spare time, live updates.
**Time budget:** 30–60 min per day

## Plan for the week

| Day | Date | Task | Status |
|---|---|---|---|
| 8 | Fri 28 Nov | DB design: menu items, orders, order items, allowed status steps enforced by the DB | ✅ Done. 220 tests |
| 9 | Sat 29 Nov | Order service + API: manual entry for all 4 channels, totals in paise, audit | ✅ Done 30 Nov. 369 tests |
| 10 | Sun 30 Nov | Status changes + delay flag + cancel with reason; role rules per step | ✅ Done 1 Dec |
| 11 | Mon 1 Dec | Kitchen queue: spare time = due − now − cook time, most urgent first, "at risk" flag | ✅ Done 2 Dec. 416 tests |
| 12 | Tue 2 Dec | Live updates (WebSockets) with login check on connect | ✅ Done 3 Dec. 434 tests |
| 13 | Wed 3 Dec | Edge cases: duplicate entry, menu changes after ordering, timezones, big orders | ✅ Done 4 Dec. 456 tests |
| 14 | Thu 4 Dec | Week 2 review, README API table, role matrix updated | ✅ Done 4 Dec |

**Design rules this week** (from the README):
- No duplicate orders: unique `(source, external_order_id)`.
- Delay is a flag, not a status.
- Swiggy/Zomato are typed in by hand for now.
- Money is stored as whole paise (integers), never decimals or floats.

---

## Daily log

### Day 8 — Fri 28 Nov (orders database design)
**Done**
- Branch `feat/orders-schema`. Migration `0004`: tables `menu_items`, `orders`, `order_items`.
- **Channels:** `swiggy`, `zomato`, `subscription`, `walk_in`.
- **Status steps:**
  - `received → preparing → ready → completed`
  - `ready → out_for_delivery → completed` (own rider)
  - `cancel` from any open step
- **Delay** is a separate flag (`is_delayed` + `delay_reason`), so an order can be *preparing and delayed* at the same time.
- Order lines store a **snapshot** of name, price and cook time, so later menu edits never change past orders.
- Index on open orders by due time, for the Day 11 kitchen queue.

**Guardrails added (all enforced by the database, tested by trying to break them as the app user)**
- 🔒 **No duplicate platform orders:** the same Swiggy/Zomato order number can't be entered twice. Swiggy/Zomato orders *must* have their order number. The same number on different platforms is fine.
- 🔒 **Status steps enforced by a trigger.**
  - New orders must start as `received`.
  - **All 30 possible changes tested**: the allowed ones work, the rest are refused.
  - `completed`/`cancelled` orders are frozen.
  - Cancelling needs a reason. A delay needs a reason.
- 🔒 **Money:**
  - Whole paise only.
  - Line total = price × quantity.
  - Quantity 1–50.
  - Order total capped at ₹1,00,000 (typo guard).
  - **The total must equal the sum of the lines, and an order must have at least one line.** Checked at commit by deferred triggers.
- 🔒 **Column-level permissions:**
  - The app can only change status, delay and cancel fields on an order.
  - **Price, total, channel, platform order number and creator are locked** after creation.
  - Order lines can't be edited at all.
  - Nothing (menu, orders, lines) can ever be deleted.
- Menu: price ₹0–10,000, cook time 1–180 min, names unique ignoring case.
- Customer data kept minimal: a name to call out, plus notes. Notes are stored as plain data (the later AI must treat them as data, not instructions).
- The migration keeps its **own frozen copy** of the status rules (migrations must not depend on app code that changes later). A test checks it equals the app's rules.

**Problems hit & fixed**
- 🐛 The totals trigger used `CASE ... NEW.id ELSE NEW.order_id`. PL/pgSQL resolves *both* branches, and orders have no `order_id` column, so the check crashed. Caught by the tests before committing. Fixed with `IF`.
- The test DB still had the old migration applied, so "upgrade to latest" didn't re-run it. Re-applied it on both the dev and test DBs. CI always uses a fresh DB, so it's unaffected.
- Rewrote a test to avoid SQL built with an f-string (ruff S608).

**Results:** `pytest` ✅ **220 passed** (66 new) · `ruff` ✅ · `alembic check` ✅

**Assumptions to confirm with the founders**
1. Platform rider pickup = `completed` straight from `ready`. Our own rider (subscriptions) goes through `out_for_delivery`.
2. An order's items can't be edited after entry; a mistake means cancel (with reason) and re-enter.
3. Typo caps: ₹10,000 per item, ₹1,00,000 per order, 50 of one item.

**Next:** Day 9 — order service + API: create orders (manual entry), menu management, who can do what, audit.

### Day 8b — Fri 28 Nov (delivery steps per channel — requested change)
**Requested:** when a rider picks up an order it should show "on the way", and only when delivered become "completed". Completed orders should sit in a separate clickable box on the same page.

**Done**
- Migration `0005` (new migration; `0004` is already on `main`, and pushed migrations are never edited): status rules now depend on the **channel**.
  - **Swiggy, Zomato, subscription:** `ready → on the way → completed (delivered)`. **Can't skip "on the way"** (DB refuses).
  - **Walk-in:** `ready → completed (collected)`. **Can never be "on the way"** (DB refuses).
- Screen labels: `out_for_delivery` is shown as **"On the way"**, `received` as **"New"** (`STATUS_LABELS`).
- `docs/ui-requirements.md` (new): orders page layout. Live orders grouped by step, with **"Completed today (N) ▸" and "Cancelled today (N) ▸" as collapsible boxes** at the bottom, closed by default. Delay shown as a badge. Only allowed next-step buttons shown. To be built in week 3.
- Tests: every status change **for every channel** (115 combinations), plus explicit "must go on the way" and "walk-ins never on the way" tests, and a check that migration `0005`'s frozen rules equal the app's rules.

**Results:** ✅ 309 tests passed · `ruff` ✅ · `alembic check` ✅
- ⚠️ One full run took 50 min instead of ~30 s. A rerun with timings took **32.7 s** (slowest test 1.1 s), with no stuck DB connections, so the cause was the machine (most likely sleep), not the code.

**Open questions for the founders** (also in `docs/ui-requirements.md`)
1. Swiggy/Zomato don't tell us when their rider delivers. Who taps "Delivered", or auto-complete after X minutes "On the way"?
2. Does "Completed today" mean since midnight IST, or since opening time?

### Extra — Fri 28 Nov (founder questions)
- `docs/founder-questions.md`: every open question, in priority order, with space for answers.
  - 🔴 this week: menu with prices and cook times; people and roles; how orders flow (who enters them, the "Delivered" tap vs auto-complete, cancel + re-enter, "today", typo limits, due times); 7 days of real order counts (stage 0).
  - 🟡 next 2–3 weeks: subscriptions (plans, cutoff, pick link); groceries (amounts, suppliers, buffer); money (commissions, payouts, business vs personal).
  - 🟢 later: running cost, tablet and Wi-Fi, integration quote, customer data.
- Nithyaa asks the founders tomorrow (29 Nov). The answers shape Day 9's menu and order API.

### Extra — Fri 28 Nov (roles fitted to the real team)
**Decided with Nithyaa:**
- Mom = **admin**, Aunt = **admin**: both have everything, incl. the food/kitchen page.
- Hired cook = **cook**: kitchen screen only.
- 2 delivery boys = **rider**: own deliveries; customer name, address and phone until delivered.
- Helper: no login for now.

**Done**
- Migration `0006`: roles are now `admin`, `cook`, `rider`; **`founder` removed** (Mom and Aunt are the founders and are admins).
  - 🔒 The migration **refuses to run** if anyone still has the founder role. It never silently promotes people to admin. Tested.
- Tests updated for 3 roles. New test: the `founder` role is rejected by the app and the DB.
- README: new **Roles** table; API table now admin / cook / rider.
- `docs/ui-requirements.md`: "who sees which screen" table (cook: no prices or customer details; rider: contact details hidden after delivery).
- `docs/founder-questions.md`: section 2 marked answered, with 2 follow-ups (login names; helper later). Questions about prices and profit now say "only Mom & Aunt, correct?".

**Results:** `pytest` ✅ **302 passed** · `ruff` ✅ · `alembic check` ✅ · dev DB at `0006`

### Extra — Sat 29 Nov (founder questions v2 + PDF)
**From Nithyaa:**
- 3a was unclear: reworded. It now asks who adds **walk-in** orders to the Chopstop app.
- 3f answered: walk-in customers **eat at the table**, and the helper serves the food. So for walk-ins, "Completed" = **"Served"**. New follow-up: who taps "Served", since the helper has no login?
- **Swiggy/Zomato must not be typed.** Orders should arrive **automatically** when accepted in their apps, using a safe option.
- The WhatsApp Business **API** seems hard to get: added the real options.

**Done**
- `docs/founder-questions.md`:
  - **Section 9:** automatic Swiggy/Zomato options with cost and safety:
    - A. approved integration partner (recommended; quote needed; reported ₹700–15,000/month)
    - B. POS such as Petpooja (only if it can forward orders to us)
    - C. typing (stop-gap only)
    - D. scraping or bots (not safe)
    - Plus 6 questions to ask integration companies on the quote call.
  - **Section 10:** WhatsApp options:
    - A. free Business app + pick link (start here)
    - B. official API through a partner company (Meta verification; "coexistence" keeps the same number; about ₹0.86 per marketing message and ₹0.12 per utility message + GST + partner fee)
    - C. unofficial bots (not safe)
  - "Already decided" updated: no scraping or unofficial tools ever; Delivered vs Served; roles.
- **`docs/founder-questions.pdf`**: printable A4 version.
  - Answer boxes to write in; blank menu table rows.
  - **NOW / SOON / LATER** labels (emoji can't print).
  - ₹ shown correctly (Segoe UI font). Every page checked by rendering it to an image.
- `tools/md_to_pdf.py`: rebuilds the PDF after edits (command in the file header).
- README rule 7: Swiggy/Zomato come in automatically via an approved partner; manual entry is only a stop-gap.
- `docs/ui-requirements.md`: walk-in = "Served"; completed shown as Delivered / Served.

**Fixed while making the PDF:** empty table rows were dropped; bold lines showed as grey notes; numbered lists lost their numbers; the table labels "NO No" and "SOON" were reworded.

### Extra — Sat 29 Nov (guide for Mom)
- `docs/guide-for-mom-swiggy-zomato-whatsapp.md` + **`.pdf`** (5 pages), in plain language for Mom. It covers:
  - what we want; why we can't connect directly ("approved middle company", like GPay for a bank)
  - the 3 companies (UrbanPiper, LimeTray, Restrologic) and what we know about each, with honest notes on unreliable prices
  - the **POC**: no self sign-up; you must talk to their sales person first
  - unsafe shortcuts (screen reading, unofficial bots); why not Petpooja/POS as the main system
  - the UrbanPiper overlap (supplier, not a replacement; don't pay twice)
  - auto on/off safety rules
  - step-by-step how to start; what to keep ready (FSSAI, Swiggy/Zomato IDs, GST)
  - questions to ask on the call, plus warning signs
  - a ready-to-send message; WhatsApp options
  - **7 decisions with answer boxes**
- Checked the research pasted from elsewhere:
  - Swiggy/Zomato needing middleware: confirmed
  - LimeTray Merge: confirmed
  - Restrologic: exists, but prices are unverified and inconsistent, and the site targets large businesses
  - "Wera Merge API": not found; probably mixed up with LimeTray
- `tools/md_to_pdf.py`: footer now uses each document's own title.

### Day 9 — Mon 30 Nov (menu + order API)
**Context:** no reply yet from the founders, so the menu was built to work for any answer to question 1a (same or different prices per platform).

**Done**
- Migration `0007`: each dish has a walk-in price plus **optional Swiggy and Zomato prices** (empty = use the walk-in price).
  - The CHECK limits were written by hand: **Alembic doesn't detect CHECKs added to existing tables**, and neither does the drift test. A test inserts a bad price to prove they exist.
- **Menu API** (admin only):
  - `GET/POST /menu`, `PATCH /menu/{id}`.
  - Every change is audited with **old and new values** and an optional reason.
  - Separate audit actions: `price_changed`, `item_switched_off`/`on`, `item_updated`.
  - "No change" writes nothing (no noise).
- **Orders API** (admin only for now): `POST /orders`, `GET /orders`, `GET /orders/{id}`.
  - The response includes the screen label ("New", "Delivered"/"Served") and the allowed next steps for that channel.
- `orders/service.create_order()`: the single path every order takes, including the integration partner later, so all channels get the same checks.

**Guardrails added**
- 🔒 **Prices only from the menu.** Requests containing prices, totals or a status are refused (422). The order total is calculated by the server, and the DB checks it again at commit.
- 🔒 **Unknown fields are refused, not ignored** (`extra="forbid"`) on menu and order inputs.
- 🔒 **No duplicates:**
  - the same Swiggy/Zomato number → **409**, naming the existing order (spaces trimmed)
  - a race between two entries fails cleanly
- 🔒 **Sold-out dishes can't be ordered.** Unknown dishes are refused.
- The same dish on two lines is merged; max 50 per dish, max 30 lines; ₹1,00,000 order cap.
- Due time must include a timezone, can't be more than 10 min in the past, and can't be more than 7 days ahead.
- 🔒 **No personal data in the permanent audit log:** customer name and notes are kept out of `order.created` (tested).
- Cook and rider: **403** on the menu (they never see prices) and on entering or listing orders.
- The role matrix caught all 6 new endpoints until they were declared (guardrail working).

**Not done yet (on purpose)**
- Orders from the integration partner: `created_by_user_id` must be a real user today, so partner orders will need a small migration (a system/integration identity) when the partner is chosen.
- Status buttons (Day 10) and the cook's price-free kitchen view (Day 11).

**Results:** `pytest` ✅ **369 passed** (43 new + updated role matrix) · `ruff` ✅ · `alembic check` ✅ · dev DB at `0007`

**CI note (Day 9):**
- The first CI run **failed in "Tests"**, although all 369 pass locally, including on a fresh throwaway Postgres set up exactly like CI.
- GitHub job logs need a login, so the failing test couldn't be seen.
- Added a test hook: in CI, **every failure becomes a GitHub annotation** (readable through the public API).
- The rerun passed, so it was an **intermittent (flaky) failure**. The cause is unknown for now. If it happens again, the annotation will name the test.
- Open item: watch for it; suspects are time- or rate-limit-dependent tests.

### Day 10 — Tue 1 Dec (status buttons, delay, cancel)
**Done**
- `orders/status.py`: one readable place for **who can tap what**:
  - **admin:** every step the channel allows, plus Cancel (reason required)
  - **cook:** Preparing, Ready, and **Served for walk-ins** (assumption; founder question 3f-2); can flag "Delayed"; **never** cancels
  - **rider:** nothing yet. Picked up / Delivered need rider assignment (week 4); admins tap them until then
- `POST /orders/{id}/status` (`from_status` → `to_status`, reason) and `POST /orders/{id}/delay`.
- The response is deliberately small (status, label, delay, **buttons for this person**). **No prices or totals**, because the cook uses it.
- Delivered vs Served label helper shared by all responses.

**Guardrails added**
- 🔒 Both the **channel rules** (also a DB trigger) **and** the role rules must allow a step.
- 🔒 **No double taps or two-tablet clashes:** each tap says which status it expects. If it already changed → **409 "already X, refresh"**. The order row is locked while changing.
- 🔒 Cancel needs a real reason (≥3 chars). "Delayed" needs a reason. Finished orders can't be flagged.
- Every tap is audited: `order.status_changed` / `order.cancelled` / `order.delay_flagged` / `order.delay_cleared`, with who and why. A repeated identical delay writes nothing.
- Role matrix: the 2 new endpoints are admin + cook (it caught them until declared).

**Tests**
- **Every role × channel × possible step (~230 cases)**, with the expected permissions written by hand in the test (not copied from the code).
- **Planted-bug check:** temporarily let the cook cancel → the matrix caught it on all 4 channels (and so did the separate test). Code restored.
- Speed: the first version (230 separate tests, each creating users with Argon2) took >5 min. Restructured into one loop that collects all mismatches: **32 s**.

**Still open:** rider buttons (week 4), who taps "Served" (3f-2), auto-complete for Swiggy/Zomato deliveries (founder question 3b).

### Day 11 — Wed 2 Dec (kitchen queue)
**Done**
- New **kitchen** module. `GET /kitchen/queue` (admin + cook) shows New / Preparing / Ready orders.
- **Spare time = due − now − remaining cook time.**
  - Order cook time = its slowest dish (dishes cook side by side).
  - Once "Preparing", minutes already cooked are subtracted.
  - Spare time is rounded down (4.9 min counts as 4: err on the side of urgency).
- **Urgency:** `late` (no spare time / overdue), `at_risk` (< 5 min, a setting: `KITCHEN_AT_RISK_MINUTES`), `ok`, `waiting` (Ready, shown last).
- Sorted most urgent first. Counts per urgency for the screen header. Buttons per person.
- The `status_label` helper moved into the orders model, so the kitchen doesn't import the orders *router* (modules talk through services/models).

**Guardrails added**
- 🔒 The kitchen card **never contains prices, totals or customer names**. A test checks the exact list of fields and searches the raw response.
- Notes are passed as plain text (cooking instructions), never acted on.
- Riders: no kitchen screen (403).
- The timing maths is a pure function with a fixed clock: every boundary is tested exactly (threshold, rounding, overdue, cooking longer than expected, Ready never flagged, timezone required).

**Test speed (the suite had grown to 3.5 min)**
- Tests now use a **light Argon2 setting** (only in `conftest.py`). Real passwords keep t=3 / 64 MiB / p=4, and a **new test pins those production values** (plus the dummy timing hash), so the shortcut can't leak into the app.
- The permission matrix reuses an order after a refused tap (same cases, far fewer orders): 46 s → 22 s. It still catches the planted cook-can-cancel bug (re-checked).
- Full suite: **210 s → 94 s**.

**Other**
- Docker Desktop was closed again (no Windows restart since 17 Nov, so auto-start can't help). Restarted it; the DB came back by itself.

**Results:** `pytest` ✅ **416 passed** · `ruff` ✅ · `alembic check` ✅

### Day 12 — Thu 3 Dec (live updates)
**Done**
- New **live** module: WebSocket `/ws`, plus a hub that hands "something changed" notes to connected screens.
- Events: `order.changed` (created / status / delay) → admin + cook; `menu.changed` → admin only. Riders: none yet (week 4).
- Published from the orders and menu endpoints **after the database commit**.
- Login token claims now include the expiry time. New `get_session_factory()`: the socket opens a short DB session per check instead of holding one for hours.

**Guardrails added**
- 🔒 **Notify, then fetch:** events carry only ids, status and the delay flag. **Never prices, totals, names or notes.** The hub **refuses** any event with extra fields (tested). Screens re-load through the API, which enforces roles.
- 🔒 **Login inside the connection, not in the URL** (URLs end up in logs). Must log in within 5 s → otherwise closed `4401`.
- 🔒 **Re-checked before every event and every 30 s:** logout everywhere, deactivation, role change and token expiry all end the connection (`4401`). **Planted-bug check:** disabling the re-check made both revocation tests fail. Restored.
- 🔒 **Other websites can't connect** (Origin must be in `CORS_ORIGINS` → else `4403`).
- Only committed changes are announced: a refused duplicate order produces **no** event (tested).
- Limits: 5 connections per person, 50 total (`4429`). Client messages max 4 KB (`1009`). A screen that falls >100 events behind is closed (`1013`) and reconnects.
- Deny-by-default can't see WebSockets (no HTTP request), so a new test **pins the socket list to exactly `/ws`**.

**Problems hit & fixed**
- Two test sockets re-checked logins at the same moment through the one shared test session (not thread-safe), so one connection dropped. Test-only fix: the shared session (sockets **and** API requests) takes turns behind a lock. The real app gives every check its own session.
- Test sockets that the server closed were never formally closed by the test (possible stray threads). Every test socket is now closed at teardown.
- One full run stalled for >10 min; it couldn't be reproduced (3 runs: 35–43 s, all passing). Logged as machine-related (like Day 8). A diagnostic run with stack dumps showed nothing stuck.

**Results:** `pytest` ✅ **434 passed** (~35 s) · `ruff` ✅ · `alembic check` ✅

**CI failure solved (Day 12):**
- The new CI annotations named the failing test: `test_customer_details_never_go_into_the_audit_log`.
- Cause: **a test bug, not a data leak.** It checked that the audit entry didn't contain `"98"` (the start of the fake phone number). But the audit entry legitimately contains the due-time timestamp, and its random microsecond digits sometimes include "98".
- That's the **unexplained Day 9 CI failure** too. Now it checks the full phone text; it passed 15 runs in a row.
- Same risk found in the kitchen test (`"24900"` as text could match timestamp digits): it now checks the price as a **value** in the response, not as text.

### Day 13 — Fri 4 Dec (edge cases + "completed today")
**🐛 Real gap found & fixed**
- The open-orders list (used by the kitchen screen) stopped at **200 orders**. On a very busy day the kitchen would have **silently missed orders**.
- Open orders are now never capped. The cap only applies when listing *all* orders including history.

**New: "Completed today" / "Cancelled today"** (for the collapsible boxes Nithyaa asked for)
- `GET /orders/finished` (admin): orders completed or cancelled during a **business day in IST**. Newest first, with counts. `?day=` for other days.
- Settings: `BUSINESS_TIMEZONE` (default Asia/Kolkata, validated) and `BUSINESS_DAY_START_HOUR` (default 0 = midnight). If the founders say "from opening time" (question 3d), it's a one-line change.
- Business-day maths tested exactly:
  - midnight vs 6 AM start
  - 23:59 vs 00:00 IST
  - 00:30 still counts as yesterday's shift when the day starts at 6 AM

**Edge cases proven by tests**
- Menu **price change, rename, cook-time change and switch-off after an order** → the existing order is unchanged (name, price, cook time, total).
- **Exact limits:**
  - ₹1,00,000 allowed, **₹1,00,000.01 refused**
  - 30 lines allowed, 31 refused
  - notes over 500 characters refused
- **Tamil, Hindi and emoji** in dish names, customer names and notes stored exactly as typed. Blank names/notes become empty, not "   ".
- **Two people entering the same Swiggy order at the same instant:** the pre-check misses it, the DB's unique constraint catches it → clean **409**, and the next order still works (no crash, no stuck session).
- A **+05:30 due time** comes back as exactly the same moment.
- A bad `day` → 422, not a crash. Cook and rider → 403 on the finished list.

**Results:** `pytest` ✅ **456 passed** (~55 s) · `ruff` ✅ · `alembic check` ✅

### Day 14 — Fri 4 Dec (week 2 wrap-up)
- **Dependency safety:** `.github/dependabot.yml`. GitHub now watches our Python libraries (uv) and CI actions weekly, and opens an update when a fix or security patch exists. Nothing merges by itself: every update goes through CI and review.
- Tried a local vulnerability scan (`pip-audit`), but Claude's permission settings blocked it (it downloads and runs a new tool). Left for Nithyaa to decide; Dependabot covers it from GitHub's side meanwhile.
- README: status, roadmap (Phase 2 done), everyday-command numbers updated.
- `progress/week-03.md` created (the screens).

---

## Week 2 review

**Planned:** orders from all 4 channels, no duplicates, status steps, kitchen queue, live updates, by 5 Dec.
**Actual:** all done by **4 Dec**, plus per-channel prices, delivery-vs-walk-in steps, "completed today" in IST, the team's real roles, the founder docs, and the guide for Mom. **Still ~4 days ahead.**

| Area | What exists now |
|---|---|
| Menu | Dishes with walk-in + optional Swiggy/Zomato prices, cook time, on/off. Every change audited with old/new values. Admin only |
| Orders | All 4 channels, one creation path; **prices only from the menu**; no duplicates (DB-enforced); totals checked by the DB at commit; nothing deleted; lines frozen |
| Status steps | Per channel, enforced by a DB trigger: delivery → **On the way** → Delivered; walk-in → **Served**. Who may tap what: admin / cook; riders in week 4. Stale taps → 409 |
| Kitchen | Queue sorted by **spare time**; late / at risk / ok / waiting; no prices or names |
| Live | WebSocket `/ws`: notify-then-fetch, login inside the connection, revocation, origin check, limits |
| History | "Completed today" / "Cancelled today" for a business day in IST |
| Safety net | **456 tests** (≈ as many lines of tests as of app code), role matrix over **21 endpoints**, socket list pinned, CI annotations, Dependabot |

**Bugs and gaps caught this week (none reached `main` broken):**
1. Totals trigger crashed (a PL/pgSQL `CASE` quirk). Caught by tests.
2. Migration price limits weren't generated by Alembic. Written by hand, with a test.
3. **Kitchen list capped at 200 open orders.** Would have hidden orders on a busy day.
4. A flaky test (searched for `"98"`, which timestamps sometimes contain). Solved thanks to the new CI annotations. A second case was found and fixed the same way.
5. Test-only thread-safety issue with shared sessions in the live tests.
6. The test suite grew to 3.5 min. Now ~55 s, with production password strength pinned by a test.

**Waiting on the founders** (see `docs/founder-questions.pdf` and `docs/guide-for-mom-swiggy-zomato-whatsapp.pdf`):
- **Menu:** real dishes, prices per channel (1a), add-ons (1b).
- Who taps **"Served"** for walk-ins (3f-2); auto-complete for Swiggy/Zomato deliveries (3b); "today" from midnight or opening time (3d); typo limits (3e).
- **Integration partner quotes** (UrbanPiper / LimeTray / Restrologic): the decision and budget (section 9).
- 7 days of order counts (Stage 0); login names for everyone (2d).

**Carried over / later**
- Rider buttons + delivery assignment (week 4). Partner-ingested orders need a system identity (small migration when the partner is chosen).
- Go-live checklist: non-superuser DB owner on the server, HTTPS, backups + restore test, `httpx2` warning, local dependency scan (needs approval).
- Docker Desktop keeps getting closed (no Windows restart since 17 Nov, so auto-start can't help).
