"""Holdings + the sector-allocation math the rebalancing feature is built on.

All the heavy lifting (per-sector market value, current %, drift vs. target)
is done in SQL with a couple of LEFT JOINs and a GROUP BY, not pulled into
Python row-by-row — that's the DBMS-course point of this file.
"""
from decimal import Decimal

from ..database import fetch_all, fetch_one


def get_holdings(user_id: int) -> list[dict]:
    return fetch_all(
        """
        SELECT h.holding_id, h.stock_id, s.ticker, s.company_name,
               sec.sector_name, h.quantity, s.current_price,
               (h.quantity * s.current_price) AS market_value
        FROM Holdings h
        JOIN Stocks s   ON s.stock_id = h.stock_id
        JOIN Sectors sec ON sec.sector_id = s.sector_id
        WHERE h.user_id = %s AND h.quantity > 0
        ORDER BY sec.sector_name, s.ticker
        """,
        (user_id,),
    )


def get_cash_balance(user_id: int) -> Decimal:
    row = fetch_one("SELECT cash_balance FROM Users WHERE user_id = %s", (user_id,))
    return row["cash_balance"] if row else Decimal("0")


def get_sector_breakdown(user_id: int) -> list[dict]:
    """One row per sector: market value of this user's holdings in that
    sector, plus their target/tolerance if they've set one. Sectors the
    user holds nothing in and has no target for still appear (value 0) so
    the frontend can always render all sectors."""
    return fetch_all(
        """
        SELECT sec.sector_id,
               sec.sector_name,
               COALESCE(SUM(h.quantity * s.current_price), 0) AS sector_value,
               ta.target_percent,
               ta.tolerance_percent
        FROM Sectors sec
        LEFT JOIN Stocks s   ON s.sector_id = sec.sector_id
        LEFT JOIN Holdings h ON h.stock_id = s.stock_id AND h.user_id = %s
        LEFT JOIN Target_Allocations ta
               ON ta.sector_id = sec.sector_id AND ta.user_id = %s
        GROUP BY sec.sector_id, sec.sector_name, ta.target_percent, ta.tolerance_percent
        ORDER BY sec.sector_name
        """,
        (user_id, user_id),
    )


def get_portfolio_summary(user_id: int) -> dict:
    """Sector allocation is measured against the INVESTED value only (sum of
    holdings at current prices) — cash is excluded, so $20k of Tech and
    nothing else is 100% Tech. With nothing invested there is no allocation
    to measure: every sector reads 0% and nothing is out of tolerance."""
    cash = get_cash_balance(user_id)
    sectors = get_sector_breakdown(user_id)
    holdings_value = sum((row["sector_value"] for row in sectors), Decimal("0"))
    total_value = cash + holdings_value
    invested = holdings_value > 0

    out_sectors = []
    for row in sectors:
        current_percent = (
            (row["sector_value"] / holdings_value * 100) if invested else Decimal("0")
        )
        target = row["target_percent"]
        tolerance = row["tolerance_percent"]
        drift = (current_percent - target) if (target is not None and invested) else None
        out_of_tolerance = (
            drift is not None and tolerance is not None and abs(drift) > tolerance
        )
        out_sectors.append(
            {
                "sector_id": row["sector_id"],
                "sector_name": row["sector_name"],
                "sector_value": row["sector_value"],
                "current_percent": current_percent,
                "target_percent": target,
                "tolerance_percent": tolerance,
                "drift_percent": drift,
                "out_of_tolerance": bool(out_of_tolerance),
            }
        )

    return {
        "cash_balance": cash,
        "holdings_value": holdings_value,
        "total_value": total_value,
        "sectors": out_sectors,
    }


def get_performance(user_id: int) -> dict:
    """Per-stock profit/loss using the average-cost method.

    Executed orders are replayed in time order: a BUY adds to the share count
    and the cost basis; a SELL books realized P/L against the average cost at
    that moment and removes that share of the basis (so sells never change
    the average cost of the shares still held). Unrealized P/L is the
    remaining shares valued at today's price minus their cost basis.
    Stocks the user has fully sold still appear, with only realized P/L.
    """
    orders = fetch_all(
        """
        SELECT o.stock_id, o.order_type, o.quantity, o.price_at_trade
        FROM Orders o
        WHERE o.user_id = %s AND o.status = 'EXECUTED'
        ORDER BY o.created_at, o.order_id
        """,
        (user_id,),
    )
    stocks = {
        s["stock_id"]: s
        for s in fetch_all(
            """
            SELECT s.stock_id, s.ticker, s.company_name, sec.sector_name, s.current_price
            FROM Stocks s JOIN Sectors sec ON sec.sector_id = s.sector_id
            """
        )
    }

    books: dict[int, dict] = {}
    for o in orders:
        b = books.setdefault(
            o["stock_id"], {"qty": 0, "cost": Decimal("0"), "realized": Decimal("0"), "bought": 0, "sold": 0}
        )
        qty, price = o["quantity"], o["price_at_trade"]
        if o["order_type"] == "BUY":
            b["qty"] += qty
            b["cost"] += price * qty
            b["bought"] += qty
        else:
            avg = b["cost"] / b["qty"]
            b["realized"] += (price - avg) * qty
            b["cost"] -= avg * qty
            b["qty"] -= qty
            b["sold"] += qty

    rows = []
    for stock_id, b in books.items():
        s = stocks[stock_id]
        qty = b["qty"]
        cost_basis = b["cost"] if qty else Decimal("0")
        market_value = s["current_price"] * qty
        unrealized = market_value - cost_basis
        rows.append(
            {
                "stock_id": stock_id,
                "ticker": s["ticker"],
                "company_name": s["company_name"],
                "sector_name": s["sector_name"],
                "quantity": qty,
                "shares_bought": b["bought"],
                "shares_sold": b["sold"],
                "avg_cost": (cost_basis / qty) if qty else None,
                "current_price": s["current_price"],
                "cost_basis": cost_basis,
                "market_value": market_value,
                "unrealized_pl": unrealized,
                "unrealized_pl_percent": (unrealized / cost_basis * 100) if cost_basis else None,
                "realized_pl": b["realized"],
                "total_pl": unrealized + b["realized"],
            }
        )
    # Open positions first (largest first), then fully-sold stocks.
    rows.sort(key=lambda r: (r["quantity"] == 0, -r["market_value"], r["ticker"]))

    total_cost = sum((r["cost_basis"] for r in rows), Decimal("0"))
    total_unrealized = sum((r["unrealized_pl"] for r in rows), Decimal("0"))
    return {
        "stocks": rows,
        "total_cost_basis": total_cost,
        "total_market_value": sum((r["market_value"] for r in rows), Decimal("0")),
        "total_unrealized_pl": total_unrealized,
        "total_unrealized_pl_percent": (total_unrealized / total_cost * 100) if total_cost else None,
        "total_realized_pl": sum((r["realized_pl"] for r in rows), Decimal("0")),
        "total_pl": sum((r["total_pl"] for r in rows), Decimal("0")),
    }


def get_rebalance_suggestions(user_id: int, min_trade_percent: Decimal = Decimal("1")) -> dict:
    """Trades that would bring every targeted sector back to its exact target
    at current prices, keeping the invested total about the same (sells fund
    the buys; cash is left alone).

    Overweight sectors sell from their largest positions first; underweight
    sectors add to their largest position by value (or the cheaper stock if none).
    Trades smaller than `min_trade_percent` of the invested value are skipped
    as noise. Suggestions only — nothing is executed.
    """
    summary = get_portfolio_summary(user_id)
    invested = summary["holdings_value"]
    if invested <= 0:
        return {"invested_value": invested, "cash_balance": summary["cash_balance"], "trades": []}

    stocks = fetch_all(
        "SELECT stock_id, ticker, company_name, sector_id, current_price FROM Stocks ORDER BY stock_id"
    )
    held = {h["stock_id"]: h["quantity"] for h in get_holdings(user_id)}
    min_value = invested * min_trade_percent / 100

    trades = []
    for sec in summary["sectors"]:
        if sec["target_percent"] is None:
            continue
        diff = sec["target_percent"] / 100 * invested - sec["sector_value"]  # + buy, - sell
        if abs(diff) < min_value:
            continue
        in_sector = [s for s in stocks if s["sector_id"] == sec["sector_id"]]
        if diff < 0:
            for s in sorted(in_sector, key=lambda s: -held.get(s["stock_id"], 0) * s["current_price"]):
                if diff >= 0:
                    break
                qty = min(held.get(s["stock_id"], 0), int(round(-diff / s["current_price"])))
                if qty > 0:
                    trades.append(_suggestion("SELL", s, qty, sec))
                    diff += qty * s["current_price"]
        else:
            # Add to the position with the most money in it (or the cheaper stock if none).
            s = max(in_sector, key=lambda s: (held.get(s["stock_id"], 0) * s["current_price"], -s["current_price"]))
            qty = int(round(diff / s["current_price"]))
            if qty > 0:
                trades.append(_suggestion("BUY", s, qty, sec))

    trades.sort(key=lambda t: (t["order_type"] != "SELL", -t["approx_value"]))
    return {"invested_value": invested, "cash_balance": summary["cash_balance"], "trades": trades}


def _suggestion(order_type: str, stock: dict, qty: int, sector: dict) -> dict:
    return {
        "order_type": order_type,
        "stock_id": stock["stock_id"],
        "ticker": stock["ticker"],
        "company_name": stock["company_name"],
        "sector_name": sector["sector_name"],
        "quantity": qty,
        "price": stock["current_price"],
        "approx_value": stock["current_price"] * qty,
    }
