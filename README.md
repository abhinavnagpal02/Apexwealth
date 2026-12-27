# ApexWealth

A portfolio-tracking and rebalancing-alert system: investors trade stocks,
track sector allocation against personal targets, and get alerted when a
sector drifts outside their tolerance. Admin actions are limited to market
simulation and demo helpers: changing a stock's price, moving a whole
sector, and rebalancing every portfolio.

This bundle is everything needed to run the project end to end:

```
apexwealth/
├── ApexWealth Launcher.bat       double-click: Start/Stop window (see section 0)
├── launcher/                     the launcher window + database setup helper
├── database/
│   └── apexwealth_schema.sql     MySQL DDL + seed data (8 tables)
├── backend/                      FastAPI REST API (raw SQL via PyMySQL, no ORM)
│   ├── requirements.txt
│   ├── .env.example
│   └── app/
│       ├── main.py               FastAPI app + router registration
│       ├── config.py             env var loading
│       ├── database.py           PyMySQL connection pool + query helpers
│       ├── security.py           bcrypt password hashing, JWT issue/verify
│       ├── schemas.py            Pydantic request/response models
│       ├── deps.py               auth dependencies (current user, admin key)
│       ├── services/             one file per table/feature — this is where the SQL lives
│       └── routers/              one file per API resource
└── frontend/                     plain HTML/CSS/JS single-page app (no build step)
    ├── index.html
    ├── style.css
    ├── config.js                 API_BASE URL — edit if the backend isn't on localhost:8000
    └── app.js
```

## 0. Showcase mode: one click, no terminal (Windows)

Double-click **`ApexWealth Launcher.bat`** in the project folder. A small
window opens with one big button:

- **Start** checks that MySQL is running (if the MySQL Windows service is
  stopped it offers to start it; Windows asks for permission), prepares
  `backend\venv`, starts the backend, waits until `/health` answers, then
  serves the frontend and opens `http://localhost:5500` in your browser.
- **Stop**, or closing the window, shuts the frontend and the backend down.
  If the launcher is ever force-closed, Windows ends the servers with it.

Three status dots show MySQL / backend / frontend. **Show details** shows
the servers' live output (also saved to `launcher\launcher.log`),
**Edit settings** opens `backend\.env` in Notepad, and **API docs** opens
Swagger.

While it's running, the **Demo actions** card replaces the two demo `.bat`
files below, with no terminal window:

- **Market shock**: pick a sector and a percent (default Energy +60%) and
  press **Apply shock**. Out-of-range portfolios get the alert pop-up within a
  few seconds, so log in on the frontend first to show it happening.
- **Rebalance all**: after a confirmation, it places the suggested BUY/SELL
  orders for every user with targets. The orders are real and appear in each
  user's order history.

The result of each action is shown under the buttons, with per-stock and
per-user detail in **Show details**.

The first Start on a new PC can take a minute or two:

- A `backend\venv` copied from another computer is re-linked to your own
  Python 3.12, so nothing has to be downloaded. If that isn't possible, a
  fresh venv is created and `requirements.txt` is installed (this needs
  internet once).
- If the `apexwealth` database doesn't exist yet, it offers to create it and
  load the demo data from `database/apexwealth_schema.sql`. It only offers
  this when the database is missing, so an existing database is never reset.

Needs: Python 3.10–3.13 (3.12 recommended; tkinter is included by default),
MySQL installed, and your MySQL password in `backend\.env`. Tip: press
Start and Stop once before the showcase, so the first-run setup is done.

The same window works on macOS/Linux: `python3 launcher/apexwealth_launcher.pyw`.
The manual steps below still work exactly as before.

## 1. Prerequisites

- MySQL 8.0.16+ (CHECK constraints are only enforced from 8.0.16)
- Python 3.10+
- Any modern browser

## 2. Create and seed the database

```bash
mysql -u root -p < database/apexwealth_schema.sql
```

This creates all 8 tables with their constraints and indexes, and seeds
`Sectors` (Tech, Banking, Energy) plus two stocks per sector (AAPL/MSFT,
JPM/BAC, XOM/CVX). The script creates the `apexwealth` database if needed. It's safe to
re-run — it drops and recreates the tables first.

**Auto-reload:** while the backend is running, saving `apexwealth_schema.sql`
re-runs it automatically (edits made while the backend was stopped are
applied on its next start). The frontend notices within a few seconds and
returns to the login screen. Because the script rebuilds every table, **each
reload wipes all users, orders, targets and alerts**. Set
`SCHEMA_AUTO_RELOAD=false` in `backend/.env` to turn this off.

**Column rules follow the schema too.** The API and the frontend forms don't
hard-code limits the database already defines. They read them live from
MySQL (`app/db_rules.py`, served at `GET /schema/rules`): `NOT NULL`
(required vs. optional), `VARCHAR(n)` length, `DECIMAL(p,s)` size and
decimal places, `DEFAULT` values, and simple `CHECK`s (`>=`, `>`, `<=`, `<`
combined with `AND`, and `IN (...)`). For example, dropping `NOT NULL` from
`Users.username` makes the username optional at registration, and changing
`target_percent <= 100` to `<= 50` changes both the API check and the form's
max. Any other constraint is still enforced by MySQL and reported as a 422
error. Form fields are linked to their column with
`data-db="Table.column"` in `frontend/index.html`.

## 3. Run the backend

```bash
cd backend
python3 -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env
# edit .env: set MYSQL_USER/MYSQL_PASSWORD to match your MySQL setup,
# and pick your own JWT_SECRET and ADMIN_SECRET_KEY

uvicorn app.main:app --reload --port 8000
```

Visit `http://localhost:8000/docs` for interactive Swagger docs (FastAPI
generates this automatically from `app/schemas.py`) — useful for testing
the API directly before touching the frontend.

## 4. Run the frontend

The frontend is static files — no build step. Easiest way to serve it
(plain `file://` works in most browsers too, but a local server avoids
occasional CORS quirks):

```bash
cd frontend
python3 -m http.server 5500
```

Then open `http://localhost:5500`. If your backend isn't on
`localhost:8000`, edit `frontend/config.js` first.

## 5. Try it out

1. **Register** a user (starts with $100,000 simulated cash).
2. Go to **Trade**, buy some shares of a stock.
3. Go to **Target Allocations**, set a target % and tolerance for a sector
   (e.g. Tech: target 20%, tolerance 5%).
4. Buy enough of that sector's stocks to push your actual allocation past
   `target ± tolerance` — an alert is logged automatically and shows up
   under **Alerts**.
5. Watch the **Market** tab: a background simulator moves every price every
   few seconds (see `MARKET_SIM_*` in `.env`), and every investor's targets
   are re-checked for drift after each move. To set a specific price by
   hand, call `PUT /admin/stocks/{id}/price` from `http://localhost:8000/docs`
   with the `ADMIN_SECRET_KEY` from your `.env` as the `X-Admin-Key` header —
   there is deliberately no admin screen in the frontend.

## Demo helpers (double-click, Windows)

The launcher's **Demo actions** card (section 0) does the same thing without a
terminal. These scripts still work on their own. Both need the backend
running and read `ADMIN_SECRET_KEY` from `backend/.env`.

- **`market_shock.bat`**: moves a whole sector at once (default Energy +60%)
  so portfolios fall out of balance and users get the alert pop-up with
  suggested trades. From a terminal: `market_shock.bat Tech -40`.
  Calls `POST /admin/market-shock`.
- **`rebalance_all.bat`**: for every user with targets, places the suggested
  BUY/SELL orders to move each portfolio back toward its targets (real
  orders, visible in order history). It lands exactly on target only when
  the user's targets total 100% and cover every sector they hold, and buys
  aren't limited to available cash, so a buy can be rejected. Calls
  `POST /admin/rebalance-all`.

## How the rebalancing logic works

- `Holdings` is never written directly — the only way a row changes is
  through `POST /orders`, which runs as one DB transaction with row locks
  (`SELECT ... FOR UPDATE`) on the stock and the user's cash/holding, so
  concurrent trades can't corrupt the balance.
- A `BUY` that exceeds cash, or a `SELL` for more shares than held, is not
  an error — it's persisted as `Orders.status = 'REJECTED'` (a real audit
  trail of attempted trades), while the cash/Holdings mutation is skipped.
- A sector's allocation is its share of the user's **invested value**
  (holdings at current prices) — **cash is not counted**. Buying $20k of
  Tech and nothing else makes the portfolio 100% Tech. With nothing
  invested there is no allocation, so no alerts fire.
- After every **executed** order, every **admin price update**, and every
  **market-simulator tick**, the affected users' sector allocations are
  recomputed (`app/services/portfolio_service.py::get_portfolio_summary`)
  and compared to their `Target_Allocations` rows. If
  `|current % − target %| > tolerance`, a snapshot row is written to
  `Alert_Log`. All of a user's sectors are re-checked, since any trade or
  price move shifts every sector's share.
- **One alert per breach.** `Target_Allocations.alert_open` remembers that
  the current breach has been alerted, so a sector that stays out of
  tolerance doesn't alert again on every check. It re-arms when the sector
  returns within tolerance or the user edits that target.
- New alerts pop up in the frontend (it polls `GET /alerts/unseen`); the
  user's OK sets `Alert_Log.seen_at` via `POST /alerts/seen`.

## API reference (also browsable at `/docs`)

| Method & path | Auth | Purpose |
|---|---|---|
| POST /auth/register | — | Create a user (does not log in — no JWT) |
| POST /auth/login | — | Returns a JWT |
| GET /auth/me | user | Current user's profile |
| GET /sectors, GET /stocks | user | Market reference data |
| GET /stocks/live | user | Every stock with its recent price history (Market tab) |
| POST /orders | user | Place a BUY/SELL order |
| POST /orders/preview | user | Dry run: would this trade push a sector further out of range? Writes nothing |
| GET /orders | user | This user's order history |
| GET /portfolio/holdings | user | This user's current holdings |
| GET /portfolio/summary | user | Cash, total value, per-sector allocation vs. target |
| GET /portfolio/performance | user | Profit & loss per stock (average-cost method) |
| GET /portfolio/rebalance-suggestions | user | Suggested BUY/SELL trades to get back to target |
| POST /portfolio/rebalance | user | Place this user's rebalancing trades as real orders |
| POST /targets | user | Set/update a sector target (upsert) |
| GET /targets | user | This user's targets |
| DELETE /targets/{id} | user | Remove a target |
| GET /alerts | user | This user's rebalancing-alert history |
| GET /alerts/unseen | user | Alerts not dismissed yet (polled for the pop-up) |
| POST /alerts/seen | user | Dismiss alerts by id |
| PUT /admin/stocks/{id}/price | admin key | Set one stock's price (simulate market movement) |
| POST /admin/market-shock | admin key | Move every stock in a sector by a percent (demo) |
| POST /admin/rebalance-all | admin key | Place rebalancing orders for every user with targets (demo) |
| GET /health | — | Liveness check used by the launcher |

"user" auth = `Authorization: Bearer <token>` from `/auth/login`.
"admin key" = `X-Admin-Key: <ADMIN_SECRET_KEY>` header, no user token needed.

## A note on testing

The DDL (`database/apexwealth_schema.sql`) was run against MySQL 8 and its
constraints (UNIQUE, CHECK, CASCADE/RESTRICT) were exercised directly. The
backend and frontend have been run end to end through the launcher (see
`launcher/launcher.log`).
