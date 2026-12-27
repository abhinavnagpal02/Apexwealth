import asyncio

import pymysql
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from . import config, database, db_rules, schema_sync
from .routers import admin, alerts, auth, orders, portfolio, schema, stocks, targets
from .services import market_sim_service

app = FastAPI(
    title="ApexWealth API",
    description="Portfolio tracking & rebalancing-alert system",
    version="1.0.0",
)

# Wide-open CORS: this is a local student project served from a plain
# file:// or localhost frontend, not a public deployment.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(stocks.router)
app.include_router(orders.router)
app.include_router(portfolio.router)
app.include_router(targets.router)
app.include_router(alerts.router)
app.include_router(admin.router)
app.include_router(schema.router)

# MySQL errors caused by the data itself (NULL in a NOT NULL column, too long,
# out of range, CHECK or foreign key violated). db_rules catches most of these
# first; this covers whatever the schema enforces that it couldn't parse.
DATA_ERRORS = {1048: 422, 1062: 409, 1264: 422, 1366: 422, 1406: 422, 1452: 422, 3819: 422}


@app.exception_handler(pymysql.err.MySQLError)
async def mysql_error(request: Request, exc: pymysql.err.MySQLError):
    code = exc.args[0] if exc.args else None
    if code in DATA_ERRORS:
        return JSONResponse({"detail": f"The database rejected this: {exc.args[1]}"}, status_code=DATA_ERRORS[code])
    return JSONResponse({"detail": "Database error"}, status_code=500)


_market_sim_task: asyncio.Task | None = None
_schema_task: asyncio.Task | None = None


@app.on_event("startup")
async def on_startup():
    global _market_sim_task, _schema_task
    database.init_pool()
    if config.SCHEMA_AUTO_RELOAD:
        schema_sync.init()
        _schema_task = asyncio.create_task(schema_sync.watch_forever())
    if config.MARKET_SIM_ENABLED:
        _market_sim_task = asyncio.create_task(market_sim_service.run_forever())


@app.on_event("shutdown")
async def on_shutdown():
    for task in (_market_sim_task, _schema_task):
        if task is not None:
            task.cancel()
    database.close_pool()


@app.get("/health", tags=["health"])
def health():
    # schema_version changes whenever the schema file is re-applied, and
    # rules_version whenever a column rule changes; the frontend polls both.
    return {
        "status": "ok",
        "schema_version": schema_sync.version,
        "schema_error": schema_sync.error,
        "rules_version": db_rules.version(),
    }
