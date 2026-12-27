"""Automatic market simulator: every tick, move every stock's price by a
random amount so investors' sector allocations drift on their own.

Each sector gets one shared random move (sectors rally or slump together,
which is what pulls allocations away from target), and each stock adds a
smaller move of its own on top. After the prices change, every target is
re-checked; a sector that newly breaches tolerance logs one alert (see
alerts_service for the one-alert-per-breach rule).
"""
import asyncio
import logging
import math
import random
from decimal import ROUND_HALF_UP, Decimal

from .. import config
from ..database import get_conn
from . import alerts_service

log = logging.getLogger("uvicorn.error")

MIN_PRICE = Decimal("1.00")


def simulate_tick(max_move_percent: float) -> int:
    """Apply one round of random price moves in a single transaction.
    Returns the number of stocks updated."""
    m = max_move_percent / 100
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT stock_id, sector_id, current_price FROM Stocks FOR UPDATE")
            stocks = cur.fetchall()
            sector_moves = {s["sector_id"]: random.uniform(-m, m) for s in stocks}
            for s in stocks:
                move = sector_moves[s["sector_id"]] + random.uniform(-m / 3, m / 3)
                # exp(move), not (1 + move): a +x% and -x% pair must cancel out.
                # With (1 + move), -3% then +3% nets -0.09%, so prices drift
                # steadily down over many ticks (volatility drag).
                new_price = (s["current_price"] * Decimal(str(math.exp(move)))).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                new_price = max(new_price, MIN_PRICE)
                cur.execute(
                    "UPDATE Stocks SET current_price = %s WHERE stock_id = %s",
                    (new_price, s["stock_id"]),
                )
                cur.execute(
                    "INSERT INTO Price_History (stock_id, price) VALUES (%s, %s)",
                    (s["stock_id"], new_price),
                )
            cur.execute("DELETE FROM Price_History WHERE recorded_at < NOW() - INTERVAL 1 DAY")
            return len(stocks)


async def run_forever() -> None:
    """Background loop started from app startup; cancelled on shutdown."""
    log.info(
        "Market simulator on: up to +/-%s%% every %ss",
        config.MARKET_SIM_MAX_MOVE_PERCENT,
        config.MARKET_SIM_INTERVAL_SECONDS,
    )
    while True:
        await asyncio.sleep(config.MARKET_SIM_INTERVAL_SECONDS)
        try:
            await asyncio.to_thread(simulate_tick, config.MARKET_SIM_MAX_MOVE_PERCENT)
            fired = await asyncio.to_thread(alerts_service.recheck_all_targets)
            if fired:
                log.info("Market simulator: %d rebalancing alert(s) logged", len(fired))
        except Exception:
            log.exception("Market simulator tick failed")  # keep running next tick
